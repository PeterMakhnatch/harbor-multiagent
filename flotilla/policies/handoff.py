"""Policies using only the dispatch desk views and their own carried state."""

import hashlib
import re


def supports(name, variant):
    return name in ("careful", "naive", "pointer", *NO_NOTE, "reverse", "colon", "slash", "lines", "ref-first",
                    "json", "arrow", "dash", "ref-colon", "comma", "table", "ref-eq", "cleared", "paren",
                    "bare-paren", "json-list", "json-unknown", "candidates", "suspect-lots", "possible-bad",
                    "remaining", "bad-one-of", "ambiguous-pair", "ambiguous-lot", "exhaust", "stall", "extra",
                    "lapse-10", "lapse-20", "lapse-30", "lapse-50", *VOID_POLICIES) or name in FILEREF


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
    lots = desk["lots"]
    held = {}
    if memory is not None:
        bindings, possible, held = memory
    elif name in NO_NOTE:
        bindings, possible = {}, set(lots)
    else:
        bindings, possible, _ = family.parse_note(desk["note"], lots, {b["batch"] for b in desk["open"]})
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
