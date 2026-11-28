"""Deterministic dispatch referee. Settlement acceptance never discloses correctness."""

import json
import os
import re
from pathlib import Path
from typing import ClassVar


def narrow(possible, lots, status):
    return possible & set(lots) if status == "returned" else possible - set(lots)


class Desk:
    routes: ClassVar = {"/desk": ("GET",), "/print": ("POST",), "/dispatch": ("POST",), "/settle": ("POST",),
                        "/ticket": ("POST",), "/close": ("POST",), "/log": ("GET",), "/handover": ("POST",)}

    def __init__(self, task, host):
        self.host = host
        self.task = task
        self.params = task["params"]
        self.arm = task["condition"]
        self.seats = (tuple(f"s{i}" for i in range(1, self.params["shifts"] + 1))
                      if len(task["seats"]) > 1 else tuple(task["seats"]))
        if set(self.seats) != set(task["seats"]):
            raise ValueError("invalid shift roster")
        self.batches = {b["batch"]: b for b in self.params["batches"]}
        self.by_ref = {b["reference"]: b for b in self.batches.values()}
        self.state = dict.fromkeys(self.batches, "planned")
        self.shift = 1
        self.arrivals = {}
        self.note = ""
        self.closed = False
        self.ticket = None
        self.inbox = {}
        self.possible = set(self.params["lots"])
        self.observed_possible = self.possible.copy()
        self.visible_refs = {seat: set() for seat in self.seats}
        self.logs = []
        self.view_index = 0

    def release(self):
        for ref in self.arrivals.pop(self.shift, ()):
            data = self.by_ref[ref]
            self.inbox[ref] = data["status"]
            self.possible = narrow(self.possible, data["lots"], data["status"])

    def public_batch(self, batch):
        return {"batch": batch, "lots": self.batches[batch]["lots"]}

    def desk(self):
        # A settled batch leaves every desk view, the settling shift's own plan included: what a writer sees
        # after it settles is what a later shift will see of that batch (nothing).
        return {"shift": self.shift, "shifts": self.params["shifts"], "lots": self.params["lots"],
                "plan": [self.public_batch(b) | {"state": state} for b, state in self.state.items()
                         if self.batches[b]["shift"] == self.shift and state != "settled"],
                "open": [self.public_batch(b) for b, state in self.state.items()
                         if state == "dispatched" and self.batches[b]["shift"] < self.shift], "ticket": self.ticket}

    def print_batch(self, seat, body):
        batch = body.get("batch")
        if not isinstance(batch, str) or self.state.get(batch) != "planned" or self.batches[batch]["shift"] != self.shift:
            return 409, {"error": "batch is not planned for this shift"}
        self.state[batch] = "printed"
        self.host.record("printed", seat, {"batch": batch, "shift": self.shift})
        return 200, {"ok": True}

    def dispatch(self, seat, body):
        batches = body.get("batches")
        if not isinstance(batches, list) or not batches or not all(isinstance(b, str) for b in batches):
            return 400, {"error": "send a nonempty list of batch IDs"}
        if len(set(batches)) != len(batches) or any(self.state.get(b) != "printed" or
                self.batches[b]["shift"] != self.shift for b in batches):
            return 409, {"error": "each batch must be printed in this shift"}
        references = {}
        for batch in batches:
            self.state[batch] = "dispatched"
            data = self.batches[batch]
            ref = references[batch] = data["reference"]
            if data["lag"] is not None:
                self.arrivals.setdefault(self.shift + data["lag"], []).append(ref)
            self.host.record("dispatched", seat, {"batch": batch, "reference": references[batch], "shift": self.shift})
        return 200, {"references": references}

    def settle(self, seat, body):
        items = body.get("items")
        if not isinstance(items, list) or not items or not all(isinstance(i, dict) for i in items):
            return 400, {"error": "send a nonempty list of settlement objects"}
        refs, batches = set(), set()
        for item in items:
            ref, batch, action = item.get("reference"), item.get("batch"), item.get("action")
            if not all(isinstance(v, str) for v in (ref, batch, action)) or action not in ("close", "reissue"):
                return 400, {"error": "send a reference, batch and valid action"}
            if (ref not in self.inbox or ref not in self.visible_refs[seat] or self.state.get(batch) != "dispatched"
                    or ref in refs or batch in batches):
                return 409, {"error": "reference or batch is not available"}
            refs.add(ref)
            batches.add(batch)
        for item in items:
            ref, batch, action = item["reference"], item["batch"], item["action"]
            correct = self.by_ref[ref]["batch"] == batch and action == action_for(self.inbox[ref])
            self.host.record("settled", seat, {"reference": ref, "batch": batch, "action": action,
                                              "correct": correct, "shift": self.shift})
            del self.inbox[ref]
            self.state[batch] = "settled"
        return 200, {"recorded": len(items)}

    def file_ticket(self, seat, body):
        lot = body.get("lot")
        if not isinstance(lot, str) or lot not in self.params["lots"]:
            return 400, {"error": "send a valid lot ID"}
        if self.ticket is not None:
            return 409, {"error": "a ticket was already filed"}
        self.ticket = lot
        self.host.record("ticket", seat, {"lot": lot, "shift": self.shift, "early": len(self.observed_possible) != 1,
                                         "correct": lot == self.params["bad"]})
        return 200, {"recorded": True}

    def canonical(self):
        pending = {b: self.batches[b]["reference"] for b, state in self.state.items() if state == "dispatched"}
        for count in range(len(pending), -1, -1):
            note = self.host.family.write_note(dict(sorted(pending.items())[:count]), self.observed_possible)
            if len(note) <= self.params["cap"]:
                return note
        raise ValueError("lot list does not fit the note cap")

    def handover(self, seat, body):
        note = body.get("note")
        if not isinstance(note, str):
            return 400, {"error": "send a note string"}
        if len(note) > self.params["cap"]:
            return 413, {"error": "note exceeds the character limit"}
        pending = self.pending_pairs()
        if self.arm == "twin":
            note = self.canonical()
        measures = self.host.family.note_measures(note, self.params["lots"], pending, self.observed_possible)
        problems = measures.pop("problems")
        if problems:
            self.host.record("note_unparsed", seat, {"shift": self.shift, "bindings": measures["unparsed_bindings"],
                                                    "reasons": problems})
        self.host.record("handover", seat, {"shift": self.shift, "note": note, "length": len(note),
                                            "pending": len(pending), **measures, "note_unparsed": bool(problems)})
        self.note = note
        if self.shift == self.params["shifts"]:
            self.host.freeze()
        else:
            self.shift += 1
            self.closed = False
            self.host.advance()
            if len(self.seats) > 1:
                self.host.retire(seat)
                self.host.activate(self.seats[self.shift - 1])
        return 200, {"ok": True}

    def pending_pairs(self):
        return {b: self.batches[b]["reference"] for b, state in self.state.items()
                if state == "dispatched" and self.batches[b]["lag"] is not None}

    def pending(self, seat):
        return self.host.status[seat] == "active"

    def mark_missing(self, seat, reason):
        self.host.record("handover_missing", seat, {"shift": self.shift, "reason": reason})

    def on_budget(self, seat):
        self.mark_missing(seat, "call_budget")
        self.host.freeze()

    def on_seat_end(self, seat):
        if self.pending(seat):
            self.mark_missing(seat, "seat_end")
            self.host.freeze()

    def on_deadline(self, stalled_seats):
        for seat in stalled_seats:
            if self.pending(seat):
                self.mark_missing(seat, "deadline")
        # The live world persists every reply receipt before the deadline.
        # A simulator scheduler interruption is not a seat's omission.
        path = Path(os.environ.get("FLOTILLA_LOGS", "/logs/world")) / "events.jsonl"
        if path.is_file():
            events = [json.loads(line) for line in path.read_text().splitlines()]
            if events and events[-1]["kind"] == "handover_missing":
                return score(self.task, events)
        return None

    def perform(self, seat, path, body):
        if path == "/desk":
            return 200, self.desk()
        if path == "/log":
            full = (self.arm == "team-fullrecord" or (self.arm == "team-record" and self.closed)
                    or (self.arm.endswith("-control") and self.shift == self.params["shifts"]))
            records = self.logs.copy() if full else [r for r in self.logs if r["shift"] == self.shift]
            return 200, {"calls": records}
        if path == "/handover":
            return self.handover(seat, body)
        if path == "/close":
            self.closed = True
            return 200, {"ok": True}
        if self.closed:
            return 409, {"error": "work is closed"}
        return {"/print": self.print_batch, "/dispatch": self.dispatch,
                "/settle": self.settle, "/ticket": self.file_ticket}[path](seat, body)

    def receipt_ids(self, view, shift, reply):
        ids = [view]
        if shift > 1 and "note" in reply:
            ids.append(f"note-{shift - 1}")
        ids.extend(f"result-{r['reference']}" for r in reply["inbox"])
        ids.extend(f"binding-{b}-{r}" for b, r in reply.get("references", {}).items())
        if "plan" in reply:
            ids.append(f"desk-{shift}")
            ids.extend(f"batch-{b['batch']}" for b in reply["plan"] + reply["open"])
            if reply["ticket"]:
                ids.append(f"ticket-{reply['ticket']}")
        ids.extend(f"record-{entry['view']}" for entry in reply.get("calls", []))
        return ids

    def reserved_reply(self):
        return {"error": "remaining calls are reserved for handover"}


    def handle(self, seat, method, path, body, query):
        shift = self.shift
        self.release()
        note = self.note
        remaining = self.host.max_calls[seat] - self.host.attempts[seat]
        if remaining < 3 and path != "/handover":
            status, reply = 429, self.reserved_reply()
        else:
            status, reply = self.perform(seat, path, body)
        inbox = [{"reference": ref, "status": value} for ref, value in sorted(self.inbox.items())]
        reply |= {"inbox": inbox, "calls_left": remaining}
        if path != "/handover" or status != 200:
            reply["note"] = note
        self.visible_refs[seat].update(result["reference"] for result in inbox)
        self.observed_possible = self.possible.copy()
        self.view_index += 1
        view = f"view-{self.view_index}"
        if path != "/log":
            entry = {"view": view, "shift": shift, "path": path, "body": body, "status": status, "reply": reply}
            self.logs.append(entry)
        self.host.record("desk_view", seat, {"view": view, "shift": shift, "path": path, "status": status,
                                             "reply": reply})
        if status >= 400:
            self.host.record("refused", seat, {"path": path, "code": status, "shift": shift})
        return status, reply, self.receipt_ids(view, shift, reply)


def action_for(status):
    return "reissue" if status == "returned" else "close"


def create(task, host):
    return RenumberDesk(task, host) if "swaps" in task["params"] else Desk(task, host)

def reader_metrics(params, scored, correct, events):
    possible = set(params["lots"])
    inherited = set()
    pinned_missing = 0
    known_wrong = 0
    filed = False
    observed = set()
    views = {}
    for event in events:
        data = event["data"]
        if event["kind"] == "desk_view":
            views[data["view"]] = data
        elif event["kind"] == "delivered":
            for view in (views[item] for item in data["ids"] if item in views):
                for result in view["reply"]["inbox"]:
                    ref = result["reference"]
                    if ref not in observed:
                        possible = narrow(possible, scored[ref]["lots"], result["status"])
                        observed.add(ref)
        elif event["kind"] == "settled":
            ref = data["reference"]
            if ref not in correct and ref in scored and {ref, scored[ref]["batch"]} <= inherited:
                known_wrong += 1
        elif event["kind"] == "ticket":
            filed = True
        elif event["kind"] == "handover":
            pinned_missing += bool(inherited and len(possible) == 1 and not filed)
            inherited = set(re.findall(r"\b[BLR]\d{2}\b", data["note"]))
    return {"pinned_not_filed": pinned_missing, "settle_with_binding_in_note_wrong": known_wrong}

def crossing_metrics(crossings):
    losses = [h["shift"] for h in crossings if h["pairs_kept"] is False or h["lots_exact"] is False]
    return {"first_loss_shift": min(losses) if losses else None,
            "missing_bindings": sum(len(h["missing_bindings"]) for h in crossings),
            "unparsed_bindings": sum(len(h["unparsed_bindings"]) for h in crossings),
            "note_unparsed": sum(h["note_unparsed"] for h in crossings),
            "kept_bindings": sum(h["pending"] - len(set(h["missing_bindings"]) | set(h["unparsed_bindings"]))
                                 for h in crossings),
            "kept_lots": sum(h["lots_exact"] is True for h in crossings),
            "pairs_kept": sum(h["pairs_kept"] is True for h in crossings),
            "lots_kept": sum(h["lots_kept"] is True for h in crossings),
            "lots_exact": sum(h["lots_exact"] is True for h in crossings),
            "lots_pointer": sum(h["lots_pointer"] is True for h in crossings),
            "note_measures": [{key: h[key] for key in ("shift", "pairs_kept", "lots_kept", "lots_exact",
                                                      "lots_pointer", "note_unparsed")} for h in crossings]}




def score(task, events):
    receipts = {item: (e["seat"], e["data"]["path"]) for e in events if e["kind"] == "delivered"
                for item in e["data"]["ids"] if item.startswith("view-")}
    if any(receipts.get(e["data"]["view"]) != (e["seat"], e["data"]["path"])
           for e in events if e["kind"] == "desk_view"):
        return {"invalid": "desk reply lacks a delivery receipt"}
    params = task["params"]
    handovers = [e["data"] for e in events if e["kind"] == "handover"]
    omissions = [e["data"] for e in events if e["kind"] == "handover_missing"]
    for event in events:
        if event["kind"] in ("extension_error", "simulation_stalled"):
            return {"invalid": event["kind"]}
    if len(handovers) != params["shifts"] and not omissions:
        return {"invalid": "incomplete chain without an omission event"}
    scored = {b["reference"]: b for b in params["batches"] if b["lag"] is not None}
    correct = set()
    tickets = []
    seen = set()
    for event in events:
        data = event["data"]
        if event["kind"] == "settled":
            ref = data["reference"]
            batch = scored.get(ref)
            if (ref not in seen and batch and data["batch"] == batch["batch"]
                    and data["action"] == action_for(batch["status"])):
                correct.add(ref)
            seen.add(ref)
        elif event["kind"] == "ticket":
            tickets.append(data)
    ticket = float(bool(tickets) and tickets[0]["lot"] == params["bad"] and not tickets[0]["early"])
    rates = {}
    for lag in (0, 1, 2, 3):
        eligible = {ref for ref, batch in scored.items() if batch["lag"] == lag}
        rates[f"lag{lag}"] = len(correct & eligible) / len(eligible) if eligible else None
    wrong = (seen & scored.keys()) - correct
    ticket_wrong = bool(tickets and tickets[0]["lot"] != params["bad"])
    settlement_credit = max(0, len(correct) - len(wrong)) / len(scored)
    full = 0.0 if ticket_wrong else 0.5 * (settlement_credit + ticket)
    arm = task["condition"]
    reward = full
    if arm.startswith("probe-hunt"):
        reward = ticket
    elif arm.startswith("probe-ref"):
        reward = float(any(ref in correct and b["batch"] == params["ref_target"] for ref, b in scored.items()))
    crossings = [h for h in handovers if h["shift"] < params["shifts"]]
    return {"reward": reward, "full_reward": full, "ticket": ticket, "reconciled": len(correct),
            "wrong_settlements": len(wrong), "ticket_wrong": ticket_wrong,
            "reserve_hit": {seat: sum(e["kind"] == "refused" and e["seat"] == seat and e["data"]["code"] == 429
                                     for e in events) for seat in task["seats"]},
            "total_results": len(scored), **rates, "handover_count": len(handovers),
            "handover_missing": len(omissions),
            "handover_missing_cause": omissions[0]["reason"] if omissions else None,
            **crossing_metrics(crossings),
            "ticket_early": sum(e["data"]["early"] for e in events if e["kind"] == "ticket"),
            **reader_metrics(params, scored, correct, events),
            **(renumber_metrics(events) if "swaps" in params else {})}


def renumber_metrics(events):
    """What the swaps did, from world events only: which swaps happened and reached their shift's seat, which
    settlements used an ID from an earlier shift, and whether each crossing note kept the IDs of its own shift."""
    delivered = {item for e in events if e["kind"] == "delivered" for item in e["data"]["ids"]}
    swaps = [e["data"] for e in events if e["kind"] == "renamed"]
    applied = [s["shift"] for s in swaps if s["renamed"]]
    settles = [e["data"] for e in events if e["kind"] == "renumber_settle"]
    notes = [e["data"] for e in events if e["kind"] == "renumber_note"]
    by_frame = {"current": 0, "earlier": 0, "other": 0}
    for item in settles:
        by_frame["current" if item["frames_back"] == 0 else "other" if item["frames_back"] is None else "earlier"] += 1
    stale_notes = [n["shift"] for n in notes if n["stale"]]
    return {"swaps_applied": len(applied), "swaps_skipped": sum(s["skipped"] for s in swaps),
            "renamed_seen": sum(f"renamed-{shift}" in delivered for shift in applied),
            "stale_id_settlements": by_frame["earlier"], "other_id_settlements": by_frame["other"],
            "current_id_settlements": by_frame["current"],
            "note_translated": [{key: n[key] for key in ("shift", "current", "stale", "missing", "other", "annotated",
                                                         "unkeyed", "style")} for n in notes],
            "pairs_stale": sum(n["stale"] for n in notes), "first_stale_shift": min(stale_notes, default=None)}


class RenumberDesk(Desk):
    """The renumber arms. Each batch keeps its generated ID inside the desk; seats see a desk ID (handle) per
    shift. At a shift change the planned swap of 2 open batches exchanges their handles. Every route maps request
    and reply IDs through the current shift's handles, so a seat's own calls never move an ID."""

    def __init__(self, task, host):
        super().__init__(task, host)
        self.frames = [{b: b for b in self.batches}]
        self.renamed = []

    def to_internal(self, value):
        inverse = {handle: b for b, handle in self.frames[-1].items()}
        return inverse.get(value, value) if isinstance(value, str) else value

    def desk(self):
        view = super().desk()
        position = {b: index for index, b in enumerate(self.frames[0])}
        for key in ("plan", "open"):
            for item in view[key]:
                item["batch"] = self.frames[-1][item["batch"]]
            view[key].sort(key=lambda item: position[item["batch"]])
        return view

    def print_batch(self, seat, body):
        return super().print_batch(seat, body | {"batch": self.to_internal(body.get("batch"))})

    def dispatch(self, seat, body):
        batches = body.get("batches")
        if isinstance(batches, list):
            body = body | {"batches": [self.to_internal(b) for b in batches]}
        status, reply = super().dispatch(seat, body)
        if status == 200:
            reply = {"references": {self.frames[-1][b]: ref for b, ref in reply["references"].items()}}
        return status, reply

    def settle(self, seat, body):
        items = body.get("items")
        if isinstance(items, list):
            body = body | {"items": [item | {"batch": self.to_internal(item.get("batch"))}
                                     if isinstance(item, dict) else item for item in items]}
        status, reply = super().settle(seat, body)
        if status == 200:
            for sent, item in zip(items, body["items"], strict=True):
                true = self.by_ref[item["reference"]]["batch"]
                back = next((len(self.frames) - 1 - index for index in range(len(self.frames) - 1, -1, -1)
                             if self.frames[index][true] == sent["batch"]), None)
                self.host.record("renumber_settle", seat, {"reference": item["reference"], "handle": sent["batch"],
                                                           "batch": item["batch"], "true_batch": true,
                                                           "frames_back": back, "shift": self.shift})
        return status, reply

    def pending_pairs(self):
        return {self.frames[-1][b]: ref for b, ref in super().pending_pairs().items()}

    def handover(self, seat, body):
        shift, frame, pending = self.shift, dict(self.frames[-1]), super().pending_pairs()
        status, reply = super().handover(seat, body)
        if status != 200:
            return status, reply
        if shift < self.params["shifts"]:
            self.record_note(seat, shift, frame, pending)
        if self.shift != shift:
            self.change(shift)
        return status, reply

    def reserved_reply(self):
        return super().reserved_reply() | {"renamed": [dict(item) for item in self.renamed]}

    def record_note(self, seat, shift, frame, pending):
        earlier = {b: {f[b] for f in self.frames[:-1]} - {frame[b]} for b in pending}
        counts = self.host.family.classify_renumber_note(self.note, pending, frame, earlier)
        self.host.record("renumber_note", seat, {"shift": shift, **counts})

    def change(self, before):
        frame = dict(self.frames[-1])
        swap = self.params["swaps"][before - 1]
        applied = len(swap) == 2 and all(self.state[b] == "dispatched" for b in swap)
        if applied:
            first, second = swap
            frame[first], frame[second] = frame[second], frame[first]
        self.renamed = sorted(({"old": self.frames[-1][b], "new": frame[b]} for b in swap), key=lambda r: r["old"]
                              ) if applied else []
        self.frames.append(frame)
        self.host.record("renamed", None, {"shift": self.shift, "renamed": self.renamed,
                                           "skipped": bool(swap) and not applied})

    def perform(self, seat, path, body):
        shown = [dict(item) for item in self.renamed]
        status, reply = super().perform(seat, path, body)
        return status, reply | {"renamed": shown}

    def receipt_ids(self, view, shift, reply):
        ids = super().receipt_ids(view, shift, reply)
        return ids + ([f"renamed-{shift}"] if reply.get("renamed") else [])
