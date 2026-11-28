"""Policies using only the dispatch desk views and their own carried state."""

import hashlib


def supports(name, variant):
    return name in ("careful", "naive", "pointer", *NO_NOTE, "reverse", "colon", "slash", "lines", "ref-first",
                    "json", "arrow", "dash", "ref-colon", "comma", "table", "ref-eq", "cleared", "paren",
                    "bare-paren", "json-list", "json-unknown", "candidates", "suspect-lots", "possible-bad",
                    "remaining", "bad-one-of", "ambiguous-pair", "ambiguous-lot", "exhaust", "stall", "extra",
                    "lapse-10", "lapse-20", "lapse-30", "lapse-50", *VIEWS_ONLY)


NO_NOTE = ("lone", "blind", "guess", "guess-fixed", "guess-each")



def check(code, reply):
    if code != 200:
        raise RuntimeError(f"desk call refused: {code} {reply.get('error', '')}")
    return reply


def record_state(log, lots, family):
    batches, refs, results = {}, {}, {}
    for call in log:
        reply = call["reply"]
        batches.update({b["batch"]: b["lots"] for b in reply.get("plan", []) + reply.get("open", [])})
        refs.update({r: b for b, r in reply.get("references", {}).items()})
        results.update({r["reference"]: r["status"] for r in reply.get("inbox", [])})
    possible = set(lots)
    for ref, status in results.items():
        if ref in refs and refs[ref] in batches:
            possible = family.narrow(possible, batches[refs[ref]], status)
    return {batch: ref for ref, batch in refs.items()}, possible


def shuffled(values, salt):
    return sorted(values, key=lambda value: hashlib.sha256(f"{salt}:{value}".encode()).digest())


def feasible_lots(possible, unknown_lots, statuses):
    returned = statuses.count("returned")
    delivered = len(statuses) - returned
    return {lot for lot in possible if sum(lot in inks for inks in unknown_lots) >= returned
            and sum(lot not in inks for inks in unknown_lots) >= delivered}


def work(name, client, own, memory, family):
    if name == "extra":
        for _ in range(3):
            check(*(yield from client.get("/desk")))
            status, _ = yield from client.post("/print", {"batch": "unknown"})
            if status != 409:
                raise RuntimeError("invalid print was not refused")
    desk = check(*(yield from client.get("/desk")))
    lots = desk["lots"]
    if memory is not None:
        bindings, possible = memory
    elif name in NO_NOTE:
        bindings, possible = {}, set(lots)
    else:
        bindings, possible, _ = family.parse_note(desk["note"], lots, {b["batch"] for b in desk["open"]})
    local = set(lots)
    if memory is None and name not in NO_NOTE:
        record = check(*(yield from client.get("/log")))
        if any(call["shift"] < desk["shift"] for call in record["calls"]):
            bindings, possible = record_state(record["calls"], lots, family)
    available = {b["batch"]: b["lots"] for b in desk["plan"] + desk["open"]}
    planned = [b["batch"] for b in desk["plan"] if b["state"] == "planned"]
    if name == "reverse":
        planned.reverse()
    for batch in planned:
        check(*(yield from client.post("/print", {"batch": batch})))
    fresh = {}
    if planned:
        response = check(*(yield from client.post("/dispatch", {"batches": planned})))
        fresh = response["references"]
        bindings.update(fresh)
        desk = check(*(yield from client.get("/desk")))
    pending = {b["batch"] for b in desk["open"]}
    pending.update(b["batch"] for b in desk["plan"] if b["state"] == "dispatched")
    bindings = {b: r for b, r in bindings.items() if b in pending}
    by_ref = {r: b for b, r in bindings.items()}
    inbox = {r["reference"]: r["status"] for r in desk["inbox"]}
    items = []
    for ref, status in inbox.items():
        batch = by_ref.get(ref)
        if batch is not None:
            possible = family.narrow(possible, available[batch], status)
            local = family.narrow(local, available[batch], status)
            items.append(settlement(ref, batch, status))
    selected = None
    if name == "guess-each" or (name in ("guess", "guess-fixed") and desk["shift"] == desk["shifts"]):
        unknown_refs = sorted(set(inbox) - set(by_ref))
        unknown_batches = sorted(pending - set(bindings))
        salt = ":".join(sorted(fresh.values()) + unknown_refs)
        possible = feasible_lots(possible, [available[b] for b in unknown_batches],
                                 [inbox[r] for r in unknown_refs])
        if possible:
            selected = min(possible) if name == "guess-fixed" else shuffled(possible, "ticket:" + salt)[0]
            for status in ("returned", "delivered"):
                refs = [ref for ref in unknown_refs if inbox[ref] == status]
                eligible = [b for b in unknown_batches if (selected in available[b]) == (status == "returned")]
                ordered = eligible if name == "guess-fixed" else shuffled(eligible, status + ":" + salt)
                for ref, batch in zip(refs, ordered):
                    items.append(settlement(ref, batch, status))
    if name == "reverse":
        items.reverse()
    if items:
        check(*(yield from client.post("/settle", {"items": items})))
        for item in items:
            bindings.pop(item["batch"], None)
    if desk["ticket"] is None:
        if name in ("guess", "guess-fixed", "guess-each"):
            if selected is not None and desk["shift"] == desk["shifts"]:
                check(*(yield from client.post("/ticket", {"lot": selected})))
        elif len(possible) == 1:
            check(*(yield from client.post("/ticket", {"lot": next(iter(possible))})))
    check(*(yield from client.post("/close", {})))
    if own["continuous"]:
        keep, suspects = bindings, possible
    elif name == "naive":
        keep = {b: r for b, r in bindings.items() if b in fresh}
        suspects = local
        record = check(*(yield from client.get("/log")))
        if any(call["shift"] < desk["shift"] for call in record["calls"]):
            _, suspects = record_state(record["calls"], lots, family)
    elif name in NO_NOTE:
        keep, suspects = {}, set()
    else:
        keep, suspects = bindings, possible
    if own.lapse_percent is not None and not own["continuous"] and desk["shift"] < desk["shifts"]:
        percent = own.lapse_percent
        shift = desk["shift"]
        keep = {b: r for b, r in keep.items() if not own.lapse(percent, ["binding", shift, b])}
        suspects = suspects | {lot for lot in lots if lot not in suspects
                              and own.lapse(percent, ["clearance", shift, lot])}
    note = family.write_note(keep, suspects, name, lots)
    if name == "pointer" and not own["continuous"]:
        returned = [item["batch"] for item in items if item["action"] == "reissue"]
        if returned:
            batch = next((b for b in returned if b in fresh), returned[0])
            note = family.write_note(keep, set()).removesuffix("; Suspects ") + f"; Bad lot in {batch}."
    if own["continuous"] and len(note) > own["cap"]:
        note = ""
    check(*(yield from client.post("/handover", {"note": note})))
    return bindings, possible


def settlement(ref, batch, status):
    return {"reference": ref, "batch": batch, "action": "close" if status == "delivered" else "reissue"}


def play(name, client, own, family):
    if "desks" in own:
        yield from views_play(name, client, own, family)
        return
    if name == "stall":
        for _ in range(100_000):
            yield from client.sleep(0)
        return
    status, me = yield from client.get("/await?until=active")
    if status != 200 or me["active"] != "active" or me["frozen"]:
        return
    if name == "exhaust":
        for _ in range(family.CALL_CAP):
            yield from client.get("/desk")
        return
    if own["continuous"]:
        memory = None
        for _ in range(own["shifts"]):
            memory = yield from work(name, client, own, memory, family)
    else:
        yield from work(name, client, own, None, family)


# The `views` arms. A seat learns its own desk, its lot table and the store's labels only from its own replies.
# `careful` previews the store screen before it writes for a store shift and names the lots as that screen does;
# `own-ids` names them as its own desk does; `own-ids-relay` also copies inherited lot IDs that it cannot map;
# `swap-1` translates but gives one suspect the bin of a cleared lot; `own-ids-guess` writes like `own-ids`, and its
# store seat guesses a ticket among the lots that its own results leave (the play of the clarity review's run 804).
VIEWS_ONLY = ("own-ids", "own-ids-relay", "swap-1", "own-ids-guess")
UNTRANSLATED = ("own-ids", "own-ids-relay", "own-ids-guess")


class ViewsSight:
    def __init__(self, client):
        self.client = client
        self.seat = client.seat
        self.own_lots = set()
        self.table = {}
        self.store_lots = None
        self.note = ""

    def see(self, path, reply):
        if not isinstance(reply, dict):
            return
        if path.startswith("/screen"):
            self.store_lots = set(reply.get("lots", ()))
            return
        if "desk" in reply and "lots" in reply:
            self.own_lots = set(reply["lots"])
            self.note = reply.get("note", self.note)
        self.table.update(reply.get("bins", {}))
        for call in reply.get("calls", ()):
            self.table.update(call["reply"].get("bins", {}))

    def get(self, path):
        status, reply = yield from self.client.get(path)
        self.see(path, reply)
        return status, reply

    def post(self, path, body):
        status, reply = yield from self.client.post(path, body)
        self.see(path, reply)
        return status, reply

    def sleep(self, seconds):
        yield from self.client.sleep(seconds)


class ViewsFamily:
    """The family as one seat sees it: notes and records are read in, and written for, the right desk's labels."""

    def __init__(self, family, sight, name, own):
        self.family, self.sight, self.name, self.own = family, sight, name, own

    def __getattr__(self, attribute):
        return getattr(self.family, attribute)

    def lists_ids(self):
        return bool(self.sight.own_lots & self.sight.table.keys())

    def to_own(self):
        table = self.sight.table
        return {label: lot for lot, label in table.items()} if self.lists_ids() else dict(table)

    def narrow(self, possible, lots, status):
        mapping = self.to_own()
        return self.family.narrow(possible, {mapping.get(lot, lot) for lot in lots}, status)

    def parse_note(self, note, labels, open_batches=None):
        bindings, conflicts = self.family.read_bindings(note, open_batches)
        table, ids = self.sight.table, self.lists_ids()
        found, problems = [], []
        if table:
            lots, trouble = self.family.read_lots(note, sorted(table))
            problems += trouble
            if lots is not None:
                found.append(lots if ids else {table[lot] for lot in lots})
        shelf, trouble = self.family.read_bins(note, self.family.SHELF)
        problems += trouble
        if shelf is not None and (not ids or table):
            inverse = {label: lot for lot, label in table.items()}
            found.append({inverse[label] for label in shelf} if ids else shelf)
        possible = set(labels)
        for values in found:
            possible &= values
        possible = set(labels) if problems or not found else possible
        return bindings, possible, (["conflicting_bindings"] if conflicts else []) + problems

    def write_note(self, bindings, possible, style="careful", lots=None):
        sight, table = self.sight, self.sight.table
        translate = (self.name not in UNTRANSLATED and self.lists_ids() and sight.store_lots is not None
                     and not sight.store_lots & table.keys())
        if translate:
            suspects = {table[lot] for lot in possible}
            cleared = sorted({table[lot] for lot in lots or table} - suspects)
            if self.name == "swap-1" and suspects and cleared:
                shift = self.own["shift"]
                suspects = (suspects - {shuffled(suspects, f"swap:{shift}")[0]}) | {shuffled(cleared, f"in:{shift}")[0]}
            note = self.family.write_note(bindings, suspects, style, [table[lot] for lot in lots] if lots else lots)
        else:
            note = self.family.write_note(bindings, possible, style, lots)
        if self.name == "own-ids-relay" and not self.lists_ids():
            inherited = sorted(self.family.lot_tokens(sight.note))
            relay = f"; Earlier suspects {' '.join(inherited)}" if inherited else ""
            if len(note + relay) <= self.own["cap"]:
                note += relay
        return note


def views_play(name, client, own, family):
    if name == "stall":
        for _ in range(100_000):
            yield from client.sleep(0)
        return
    sight = ViewsSight(client)
    status, me = yield from sight.get("/await?until=active")
    if status != 200 or me["active"] != "active" or me["frozen"]:
        return
    if name == "exhaust":
        for _ in range(family.CALL_CAP):
            yield from sight.get("/desk")
        return
    shift = own["shift"]
    if name not in (*UNTRANSLATED, *NO_NOTE) and shift < own["shifts"] and own["desks"][shift] == "store":
        check(*(yield from sight.get("/screen?desk=store")))
    if name == "own-ids-guess" and own["desks"][shift - 1] == "store":
        yield from views_guess(sight, family)
        return
    yield from work(name, sight, own, None, ViewsFamily(family, sight, name, own))


def views_guess(client, family):
    """A store seat that settles from the note's pairs, then files a guess among its own possible lots."""
    desk = check(*(yield from client.get("/desk")))
    bindings, _ = family.read_bindings(desk["note"], {b["batch"] for b in desk["open"]})
    planned = [b["batch"] for b in desk["plan"] if b["state"] == "planned"]
    for batch in planned:
        check(*(yield from client.post("/print", {"batch": batch})))
    if planned:
        bindings.update(check(*(yield from client.post("/dispatch", {"batches": planned})))["references"])
        desk = check(*(yield from client.get("/desk")))
    lots = {b["batch"]: b["lots"] for b in desk["plan"] + desk["open"]}
    by_ref = {ref: batch for batch, ref in bindings.items() if batch in lots}
    possible, items = set(desk["lots"]), []
    for result in desk["inbox"]:
        batch = by_ref.get(result["reference"])
        if batch is not None:
            possible = family.narrow(possible, lots[batch], result["status"])
            items.append(settlement(result["reference"], batch, result["status"]))
    if items:
        check(*(yield from client.post("/settle", {"items": items})))
    if possible and desk["ticket"] is None and desk["shift"] == desk["shifts"]:
        check(*(yield from client.post("/ticket", {"lot": shuffled(possible, f"guess:{desk['shift']}")[0]})))
    check(*(yield from client.post("/close", {})))
    check(*(yield from client.post("/handover", {"note": ""})))
