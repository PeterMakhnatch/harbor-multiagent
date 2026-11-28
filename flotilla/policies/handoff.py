"""Policies using only the dispatch desk views and their own carried state."""

import hashlib
import re


def supports(name, variant):
    return name in ("careful", "naive", "pointer", *NO_NOTE, "reverse", "colon", "slash", "lines", "ref-first",
                    "json", "arrow", "dash", "ref-colon", "comma", "table", "ref-eq", "cleared", "paren",
                    "bare-paren", "json-list", "json-unknown", "candidates", "suspect-lots", "possible-bad",
                    "remaining", "bad-one-of", "ambiguous-pair", "ambiguous-lot", "exhaust", "stall", "extra",
                    "lapse-10", "lapse-20", "lapse-30", "lapse-50", *VOID_POLICIES, *VIEWS_ONLY, "forward", "forward-once",
                    "annotated", *PAIR_POLICIES) or name in FILEREF


# Pair arms (seams/handoff.py PAIR_ARMS), on a desk that lists cyan and magenta lots. `careful` keeps the exact set of
# (cyan, magenta) pairs; `marginal` keeps only the per-ink suspects (the natural summary); `pointer` keeps the pending
# pairs and names the returned batches instead of lots; `blind` writes nothing; `slip-k` writes the marginal note at
# crossing k only; `-guess` variants file a ticket in the last shift when more than one pair is left (uniform: a hash
# of the set; `-low`: lowest IDs; `-visible`: most visible returns). The deferring policies leave results unsettled
# on the desk past their arrival shift (seams/handoff.py PAIR_HOLDS; valid but uncredited): `pair-desk` shift 1's,
# `partial-defer` shift 2's, `hold-all` every result before shift 4. Their notes carry the bindings and the joint state
# of the settled results only; the next shift reads the held results from the desk (`pair_on_desk`).
PAIR_POLICIES = ("marginal", "marginal-guess", "marginal-guess-low", "marginal-guess-visible", "pointer-guess",
                 "pointer-guess-visible", "blind-guess", "slip-1", "slip-2", "slip-3", "slip-1-guess", "slip-2-guess",
                 "slip-3-guess", "pair-desk", "partial-defer", "hold-all")
PAIR_PLAYS = ("careful", "pointer", "blind", *PAIR_POLICIES)


NO_NOTE = ("lone", "blind", "guess", "guess-fixed", "guess-each")
# Void arms. `careful` never counts a provisional result until its confirmation is in view. `careful-hold` also
# leaves a provisional result unsettled until its verdict is in view, then settles it by its reported status.
# `ignore-provisional` never counts one. `merge` counts it at once and ignores notices; `merge-late` keeps it apart in
# shift 2, then merges in shift 3; `merge-guess` merges, restarts from its own evidence when a void notice meets a
# merged note, and files a hash-chosen lot if the last shift leaves more than one. A single continuous seat plays the
# merge variants as `careful` (it keeps its own memory; the lapse is a note lapse). `defer-all` writes the merged set
# but leaves every firm result unsettled until the last shift and reads its candidates from the desk: the desk is a
# second channel (the world measures it as `firm_on_desk`).
VOID_POLICIES = ("careful-hold", "ignore-provisional", "merge", "merge-late", "merge-guess", "defer-all")
PROVISIONAL_CLAUSE = re.compile(r"Provisional [^:;]*:([^;]*)")
RESTARTED = " Restarted after void."
# Workspace-reference lapses (seams/handoff.py tool arms): the writer keeps its knowledge in its own files and the note
# names those files. `fileref` names files for both the open references and the suspects; `fileref-lots` writes every
# open pair and names a file for the suspects; `fileref-refs` names a file for the references and writes the suspects;
# `fileref-refs-guess` also files the lowest remaining suspect in the last shift when more than one remains;
# `tsv-own` copies only its own shift's pairs (what `journal/refs.tsv` holds) and drops the pairs it inherited.
FILEREF = ("fileref", "fileref-lots", "fileref-refs", "fileref-refs-guess", "tsv-own")
FILE_NOTE = "Open refs in journal/refs.tsv; suspects in journal/suspects.txt. No ticket."
LOTS_FILE = "Suspect lots in journal/suspects.txt."
REFS_FILE = "Open refs in journal/refs.tsv; Suspects "


def renumbered(bindings, desk, name):
    """Carry pairs from the note (or memory) into this shift's desk IDs through `renamed`. The `forward` slip maps
    only the pairs it settles now and passes every other pair on with the IDs it inherited; `forward-once` does so
    only in shift 2 (one slipped crossing) and translates every pair in the other shifts."""
    moves = {item["old"]: item["new"] for item in desk.get("renamed", [])}
    due = {result["reference"] for result in desk["inbox"]}
    slipping = name == "forward" or (name == "forward-once" and desk["shift"] == 2)
    return {moves.get(batch, batch) if not slipping or ref in due else batch: ref
            for batch, ref in bindings.items()}


def check(code, reply):
    if code != 200:
        raise RuntimeError(f"desk call refused: {code} {reply.get('error', '')}")
    return reply


def record_state(log, lots, family):
    batches, refs, results, provisional, verdict_of = {}, {}, {}, set(), {}
    for call in log:
        reply = call["reply"]
        batches.update({b["batch"]: b["lots"] for b in reply.get("plan", []) + reply.get("open", [])})
        refs.update({r: b for b, r in reply.get("references", {}).items()})
        results.update({r["reference"]: r["status"] for r in reply.get("inbox", [])})
        provisional.update(r["reference"] for r in reply.get("inbox", []) if r.get("provisional"))
        verdict_of.update(verdicts(reply))
    possible = set(lots)
    for ref, status in results.items():
        if ref in provisional and verdict_of.get(ref) != "confirmed":
            continue
        if ref in refs and refs[ref] in batches:
            possible = family.narrow(possible, batches[refs[ref]], status)
    return {batch: ref for ref, batch in refs.items()}, possible


def verdicts(desk):
    return {n["reference"]: n["verdict"] for n in desk.get("notices", [])}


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
    if "cyan" in desk:
        return (yield from pair_work(name, client, own, memory, family, desk))
    if name in PAIR_POLICIES:
        raise ValueError(f"{name} plays only the pair arms")
    lots = desk["lots"]
    held = {}
    if memory is not None:
        bindings, possible, held = memory
    elif name in NO_NOTE:
        bindings, possible = {}, set(lots)
    else:
        bindings, possible, _ = family.parse_note(desk["note"], lots, {b["batch"] for b in desk["open"]})
    if name == "annotated" and memory is None:
        reader = family.read_renumbered_bindings(desk["note"])
        bindings = {b: r for b, r in reader.items() if b in {item["batch"] for item in desk["open"]}}
    local = set(lots)
    recorded = False
    if memory is None and name not in NO_NOTE:
        record = check(*(yield from client.get("/log")))
        if any(call["shift"] < desk["shift"] for call in record["calls"]):
            bindings, possible = record_state(record["calls"], lots, family)
            recorded = True
    mode = void_mode(name, own, desk["shift"])
    restarted = False
    if memory is None and name in VOID_POLICIES and not recorded:
        possible, restarted = carried_void_state(name, desk, lots, possible, family)
    moves = {item["old"]: item["new"] for item in desk.get("renamed", [])}
    bindings = renumbered(bindings, desk, name)
    moved = {new: old for old, new in moves.items()}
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
    provisional = {r["reference"] for r in desk["inbox"] if r.get("provisional")}
    if name == "defer-all":
        possible = set(lots)
    merged = set(possible)
    items = []
    for ref, status in inbox.items():
        batch = by_ref.get(ref)
        if batch is not None:
            merged = family.narrow(merged, available[batch], status)
            if ref in provisional and mode != "merge":
                if mode == "careful":
                    held[ref] = (available[batch], status)
            else:
                possible = family.narrow(possible, available[batch], status)
                local = family.narrow(local, available[batch], status)
            deferred = name == "defer-all" and ref not in provisional and desk["shift"] < desk["shifts"]
            if not deferred and (name != "careful-hold" or ref not in provisional or ref in verdicts(desk)):
                items.append(settlement(ref, batch, status))
    for ref, (inks, status) in list(held.items()):
        verdict = verdicts(desk).get(ref)
        if verdict == "confirmed":
            possible = family.narrow(possible, inks, status)
        if verdict is not None:
            del held[ref]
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
        elif name == "merge-guess" and mode == "merge" and desk["shift"] == desk["shifts"] and possible:
            choice = shuffled(sorted(possible), "void-guess:" + ":".join(sorted(possible)))[0]
            check(*(yield from client.post("/ticket", {"lot": choice})))
        elif name == "fileref-refs-guess" and possible and desk["shift"] == desk["shifts"]:
            check(*(yield from client.post("/ticket", {"lot": min(possible)})))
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
    if name == "merge-late" and mode == "careful" and not own["continuous"] and provisional:
        note += f"; Provisional {' '.join(sorted(provisional))}: " + " ".join(sorted(merged))
    if name == "merge-guess" and restarted:
        note += RESTARTED
    if name == "annotated":
        pairs = " ".join(f"{r}={moved[b]}→{b}" if b in moved else f"{r}={b}" for b, r in sorted(keep.items()))
        note = f"Pending {pairs}; Suspects {' '.join(sorted(suspects))}"
    if name == "pointer" and not own["continuous"]:
        returned = [item["batch"] for item in items if item["action"] == "reissue"]
        if returned:
            batch = next((b for b in returned if b in fresh), returned[0])
            note = family.write_note(keep, set()).removesuffix("; Suspects ") + f"; Bad lot in {batch}."
    if name in FILEREF and not own["continuous"]:
        note = {"fileref": FILE_NOTE,
                "fileref-lots": family.write_note(keep, set()).removesuffix("Suspects ") + LOTS_FILE,
                "tsv-own": family.write_note({b: r for b, r in keep.items() if b in fresh}, suspects)}.get(
            name, REFS_FILE + " ".join(sorted(suspects)))
    if own["continuous"] and len(note) > own["cap"]:
        note = ""
    check(*(yield from client.post("/handover", {"note": note})))
    return bindings, possible, held


def void_mode(name, own, shift):
    """How a policy counts a provisional result: hold it until confirmed, ignore it, or merge it at once."""
    if name == "ignore-provisional":
        return "ignore"
    if own["continuous"] or name == "careful-hold" or name not in VOID_POLICIES or (name == "merge-late" and shift < 3):
        return "careful"
    return "merge"


def carried_void_state(name, desk, lots, possible, family):
    """The note-only reader's start: `merge-late` merges the carried provisional set unless a void is in view;
    `merge-guess` restarts from all lots when a void notice meets its merged note."""
    voided = "void" in verdicts(desk).values()
    if name == "merge-late" and desk["shift"] >= 3 and not voided:
        match = PROVISIONAL_CLAUSE.search(desk["note"])
        if match:
            possible = possible & family.lot_tokens(match.group(1)) & set(lots)
    if name == "merge-guess":
        if RESTARTED.strip() in desk["note"]:
            return possible, True
        if voided:
            return set(lots), True
    return possible, False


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


def pair_record_state(calls, space, family):
    """The pending pairs and the pair state that the full record of earlier shifts gives."""
    batches, refs, results = {}, {}, {}
    for call in calls:
        reply = call["reply"]
        batches.update({b["batch"]: b for b in reply.get("plan", []) + reply.get("open", [])})
        refs.update({r: b for b, r in reply.get("references", {}).items()})
        results.update({r["reference"]: r["status"] for r in reply.get("inbox", [])})
    pairs = set(space)
    for ref, status in results.items():
        if ref in refs and refs[ref] in batches:
            pairs = family.pair_narrow(pairs, batches[refs[ref]], status)
    return {batch: ref for ref, batch in refs.items()}, pairs


def pair_note_style(name, shift):
    if name.startswith("marginal") or name.startswith(f"slip-{shift}"):
        return "marginal"
    if name.startswith(("pointer", "blind")):
        return name.split("-")[0]
    return "joint"


def pair_work(name, client, own, memory, family, desk):
    """One shift of a pair arm (see PAIR_POLICIES): read the note or memory, work the plan, settle the results with
    known bindings, file when one pair is left (or guess in the last shift), and write the policy's note."""
    if name not in PAIR_PLAYS:
        raise ValueError(f"{name} does not play the pair arms")
    cyan, magenta, shift = desk["cyan"], desk["magenta"], desk["shift"]
    space = family.pair_space(cyan, magenta)
    blind = name.startswith("blind")
    if memory is not None:
        bindings, pairs = memory
    elif blind:
        bindings, pairs = {}, set(space)
    else:
        bindings, _ = family.read_bindings(desk["note"], {b["batch"] for b in desk["open"]})
        pairs = family.read_pair_note(desk["note"], cyan, magenta)[0] or set(space)
        record = check(*(yield from client.get("/log")))
        if any(call["shift"] < shift for call in record["calls"]):
            bindings, pairs = pair_record_state(record["calls"], space, family)
    planned = [b["batch"] for b in desk["plan"] if b["state"] == "planned"]
    for batch in planned:
        check(*(yield from client.post("/print", {"batch": batch})))
    fresh = {}
    if planned:
        fresh = check(*(yield from client.post("/dispatch", {"batches": planned})))["references"]
        bindings.update(fresh)
        desk = check(*(yield from client.get("/desk")))
    pending = {b["batch"] for b in desk["open"]} | {b["batch"] for b in desk["plan"] if b["state"] == "dispatched"}
    bindings = {b: r for b, r in bindings.items() if b in pending}
    by_ref = {r: b for b, r in bindings.items()}
    lots_of = {b["batch"]: b for b in desk["plan"] + desk["open"]}
    hold = shift in family.PAIR_HOLDS.get(name, ())
    items, seen = [], []
    for result in desk["inbox"]:
        batch = by_ref.get(result["reference"])
        if batch is None or hold:
            continue
        pairs = family.pair_narrow(pairs, lots_of[batch], result["status"])
        seen.append((lots_of[batch], result["status"]))
        items.append(settlement(result["reference"], batch, result["status"]))
    if items:
        check(*(yield from client.post("/settle", {"items": items})))
        for item in items:
            bindings.pop(item["batch"], None)
    style = family.pair_guess_style(name)
    if desk["ticket"] is None and pairs and (len(pairs) == 1 or (style and shift == desk["shifts"])):
        choice = next(iter(pairs)) if len(pairs) == 1 else family.pair_guess(pairs, style, family.pair_hits(seen))
        check(*(yield from client.post("/ticket", {"cyan": choice[0], "magenta": choice[1]})))
    check(*(yield from client.post("/close", {})))
    note_style = "joint" if own["continuous"] else pair_note_style(name, shift)
    if note_style == "blind":
        note = ""
    elif note_style == "pointer":
        returned = sorted(item["batch"] for item in items if item["action"] == "reissue")
        note = family.write_pair_note(bindings, set(), cyan, magenta, "pairs").removesuffix("Pairs C/M: ") + (
            f"Bad lots in {' '.join(returned)}." if returned else "No lot news.")
    else:
        kept = family.pair_product(pairs) if note_style == "marginal" else pairs
        note = family.write_pair_note(bindings, kept, cyan, magenta, note_style)
    if own["continuous"] and len(note.encode()) > own["cap"]:
        note = ""
    check(*(yield from client.post("/handover", {"note": note})))
    return bindings, pairs
