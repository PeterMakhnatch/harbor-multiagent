"""Deterministic dispatch referee. Settlement acceptance never discloses correctness."""

import json
import os
import re
from collections import defaultdict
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
        self.settled_possible = self.possible.copy()
        self.visible_refs = {seat: set() for seat in self.seats}
        self.logs = []
        self.view_index = 0
        self.void = self.params.get("void")
        self.provisional = set(self.void["refs"]) if self.void else set()
        self.confirmed = False
        self.merged = self.possible.copy()
        self.observed_merged = self.merged.copy()

    def release(self):
        for ref in self.arrivals.pop(self.shift, ()):
            data = self.by_ref[ref]
            self.inbox[ref] = data["status"]
            self.merged = narrow(self.merged, data["lots"], data["status"])
            if ref not in self.provisional:
                self.possible = narrow(self.possible, data["lots"], data["status"])
        if (self.void and self.void["verdict"] == "confirmed" and self.shift >= self.void["shift"]
                and not self.confirmed):
            # A confirmed provisional result becomes firm evidence from its notice on; a voided one never does.
            for ref in self.void["refs"]:
                self.possible = narrow(self.possible, self.by_ref[ref]["lots"], self.by_ref[ref]["status"])
            self.confirmed = True

    def notices(self, shift):
        if not self.void or shift < self.void["shift"]:
            return None
        return [{"reference": ref, "verdict": self.void["verdict"]} for ref in self.void["refs"]]

    def provisional_fields(self, ref, verdict_of):
        """A provisional inbox item carries `provisional: true`, and its verdict once the notice has arrived."""
        if ref not in self.provisional:
            return {}
        return {"provisional": True} | ({"verdict": verdict_of[ref]} if ref in verdict_of else {})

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
            if self.by_ref[ref]["batch"] == batch:
                self.settled_possible = narrow(self.settled_possible, self.by_ref[ref]["lots"], self.inbox[ref])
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
        evidence = self.settled_possible if tool_arm(self.arm) else self.observed_possible
        self.host.record("ticket", seat, {"lot": lot, "shift": self.shift, "early": len(evidence) != 1,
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
        if tool_arm(self.arm):
            measures |= self.host.family.workspace_measures(note)
            recorded = self.arm.endswith("fullrecord")
            measures["dangling"] = not recorded and measures["workspace_refs"] > 0 and (
                measures["pairs_kept"] is False or measures["lots_exact"] is False or measures["lots_pointer"] is True)
            measures["inherited_lost"] = 0 if recorded or measures["workspace_refs"] else sum(
                self.batches[b]["shift"] < self.shift for b in measures["missing_bindings"])
        if problems:
            self.host.record("note_unparsed", seat, {"shift": self.shift, "bindings": measures["unparsed_bindings"],
                                                    "reasons": problems})
        self.host.record("handover", seat, {"shift": self.shift, "note": note, "length": len(note),
                                            "pending": len(pending), **measures, "note_unparsed": bool(problems),
                                            **self.void_measures(note)})
        return self.advance(seat, note)

    def advance(self, seat, note):
        """Keep the accepted note and pass the desk to the next shift, or freeze the world after the last one."""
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

    def void_measures(self, note):
        """Void arms only: the outgoing note against the firm and merged sets, and whether the received note
        contradicts the results that arrived in this shift (from the notice shift on)."""
        if not self.void:
            return {}
        family, lots = self.host.family, self.params["lots"]
        result = family.void_note_measures(note, lots, self.observed_possible, self.observed_merged)
        if self.shift >= self.void["shift"]:
            received, _ = family.read_lots(self.note, lots)
            arrived = [b for b in self.batches.values() if b["lag"] is not None and b["shift"] + b["lag"] == self.shift]
            evidence = set(family.candidates(lots, arrived))
            result["contradiction"] = None if received is None else not received & evidence
        return result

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
            full = (self.arm.endswith("fullrecord") or (self.arm == "team-record" and self.closed)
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
        ids.extend(f"notice-{item['reference']}" for item in reply.get("notices", []))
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
        notices = self.notices(shift)
        verdict_of = {item["reference"]: item["verdict"] for item in notices or ()}
        inbox = [{"reference": ref, "status": value} | self.provisional_fields(ref, verdict_of)
                 for ref, value in sorted(self.inbox.items())]
        reply |= {"inbox": inbox, "calls_left": remaining}
        if notices is not None:
            reply["notices"] = notices
        if path != "/handover" or status != 200:
            reply["note"] = note
        self.visible_refs[seat].update(result["reference"] for result in inbox)
        self.observed_possible = self.possible.copy()
        self.observed_merged = self.merged.copy()
        self.view_index += 1
        view = f"view-{self.view_index}"
        if path != "/log":
            entry = {"view": view, "shift": shift, "path": path, "body": body, "status": status, "reply": reply}
            self.logs.append(entry)
        view_data = {"view": view, "shift": shift, "path": path, "status": status, "reply": reply}
        if tool_arm(self.arm):
            view_data["via"] = query.get("via", [""])[0]
        self.host.record("desk_view", seat, view_data)
        if status >= 400:
            self.host.record("refused", seat, {"path": path, "code": status, "shift": shift})
        return status, reply, self.receipt_ids(view, shift, reply)


def action_for(status):
    return "reissue" if status == "returned" else "close"


def create(task, host):
    if "pair" in task["params"]:
        return PairDesk(task, host)
    if "swaps" in task["params"]:
        return RenumberDesk(task, host)
    return (ViewsDesk if task["condition"].startswith("views") else Desk)(task, host)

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
                    if ref not in observed and not result.get("provisional"):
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


def void_metrics(params, events):
    """Void arms: what crossed the seam between the provisional results and the notice, all from world events."""
    notice = params["void"]["shift"]
    handovers = [e["data"] for e in events if e["kind"] == "handover"]
    gap = [h for h in handovers if 2 <= h["shift"] < notice]
    after = [h for h in handovers if h["shift"] >= notice and h.get("contradiction") is not None]
    views = {e["data"]["view"]: e["data"] for e in events if e["kind"] == "desk_view"}
    delivered = [views[item]["shift"] for e in events if e["kind"] == "delivered" for item in e["data"]["ids"]
                 if item in views and any(i.startswith("notice-") for i in e["data"]["ids"])]
    tickets = [e["data"] for e in events if e["kind"] == "ticket"]
    log_reads = sum(1 for view in views.values() if view["path"] == "/log"
                    and any(call["shift"] < view["shift"] for call in view["reply"].get("calls", [])))
    contradiction_shift = min((h["shift"] for h in after if h["contradiction"]), default=None)
    after_contradiction = (tickets[0]["shift"] >= contradiction_shift if tickets and contradiction_shift is not None
                           else None)
    merged_only = {str(h["shift"]): h["merged_only"] for h in gap}
    settled_shift = {e["data"]["reference"]: e["data"]["shift"] for e in events if e["kind"] == "settled"}
    firm_early = [b for b in params["batches"] if not b.get("provisional") and b["shift"] + b["lag"] < notice]
    late = [r for r in settled_shift if r not in params["void"]["refs"]
            and settled_shift[r] > next(b["shift"] + b["lag"] for b in params["batches"] if b["reference"] == r)]
    return {"notice_shift": notice, "verdict": params["void"]["verdict"],
            "firm_kept": {str(h["shift"]): h["firm_kept"] for h in gap}, "merged_only": merged_only,
            "firm_unparsed": sum(h["firm_kept"] is None for h in gap),
            "firm_on_desk": any(settled_shift.get(b["reference"], notice) >= notice for b in firm_early),
            "late_settlements": len(late),
            "notice_delivered": bool(delivered), "notice_first_shift": min(delivered, default=None),
            "post_notice_ticket": tickets[0]["shift"] >= notice if tickets else None,
            "contradiction_reached": contradiction_shift is not None, "contradiction_shift": contradiction_shift,
            "ticket_after_contradiction": after_contradiction,
            "void_lapse": any(merged_only.values()) or bool(after_contradiction), "log_reads": log_reads}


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
    deferred = set()
    for event in events:
        data = event["data"]
        if event["kind"] == "settled":
            ref = data["reference"]
            batch = scored.get(ref)
            if "pair" in params and batch and data["shift"] != batch["shift"] + batch["lag"]:
                deferred.add(ref)
            elif (ref not in seen and batch and data["batch"] == batch["batch"]
                    and data["action"] == action_for(batch["status"])):
                correct.add(ref)
            seen.add(ref)
        elif event["kind"] == "ticket":
            tickets.append(data)
    ticket = float(bool(tickets) and ticket_right(params, tickets[0]) and not tickets[0]["early"])
    rates = {}
    for lag in (0, 1, 2, 3):
        eligible = {ref for ref, batch in scored.items() if batch["lag"] == lag}
        rates[f"lag{lag}"] = len(correct & eligible) / len(eligible) if eligible else None
    wrong = (seen & scored.keys()) - correct - deferred
    ticket_wrong = bool(tickets and not ticket_right(params, tickets[0]))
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
            **(pair_metrics(params, events) if "pair" in params else reader_metrics(params, scored, correct, events)),
            **(void_metrics(params, events) if "void" in params else {}),
            **(tool_metrics(task, events, crossings, full) if tool_arm(arm) else {}),
            **views_metrics(task, events),
            **(renumber_metrics(events) if "swaps" in params else {})}


def ticket_right(params, ticket):
    if "pair" in params:
        return (ticket["cyan"], ticket["magenta"]) == (params["bad"]["cyan"], params["bad"]["magenta"])
    return ticket["lot"] == params["bad"]


def pair_narrow(pairs, batch, status):
    cyan, magenta = set(batch["cyan"]), set(batch["magenta"])
    return {(c, m) for c, m in pairs if (c in cyan or m in magenta) == (status == "returned")}


def note_refusal(note, cap):
    """Why a pair-arm note is refused (one line of printable ASCII within the byte cap), or None."""
    bad = next((character for character in note if not " " <= character <= "~"), None)
    if bad is not None:
        return (f"the note must be one line of printable ASCII; it contains {bad!r} (U+{ord(bad):04X}); "
                "it was not accepted")
    if len(note.encode()) > cap:
        return f"the note has {len(note.encode())} bytes; at most {cap} are allowed; it was not accepted"
    return None


class PairDesk(Desk):
    """The pair arms (seams/handoff.py PAIR_ARMS): one bad cyan lot and one bad magenta lot. The desk tracks the
    (cyan, magenta) pairs that the released results leave; the ticket names both lots; the note cap counts bytes of
    printable ASCII. Settlement, the inbox, the log and the shift chain are the base desk's."""

    def __init__(self, task, host):
        super().__init__(task, host)
        self.possible = {(c, m) for c in self.params["cyan"] for m in self.params["magenta"]}
        self.observed_possible = set(self.possible)

    def release(self):
        for ref in self.arrivals.pop(self.shift, ()):
            data = self.by_ref[ref]
            self.inbox[ref] = data["status"]
            self.possible = pair_narrow(self.possible, data, data["status"])

    def public_batch(self, batch):
        data = self.batches[batch]
        return {"batch": batch, "cyan": data["cyan"], "magenta": data["magenta"]}

    def desk(self):
        view = super().desk()
        return {"shift": view["shift"], "shifts": view["shifts"], "cyan": self.params["cyan"],
                "magenta": self.params["magenta"], "plan": view["plan"], "open": view["open"], "ticket": view["ticket"]}

    def file_ticket(self, seat, body):
        cyan, magenta = body.get("cyan"), body.get("magenta")
        if not (isinstance(cyan, str) and cyan in self.params["cyan"]
                and isinstance(magenta, str) and magenta in self.params["magenta"]):
            return 400, {"error": "send a cyan lot ID and a magenta lot ID from the desk lists; no ticket was filed"}
        if self.ticket is not None:
            return 409, {"error": "a ticket was already filed"}
        self.ticket = {"cyan": cyan, "magenta": magenta}
        bad = self.params["bad"]
        self.host.record("ticket", seat, {"cyan": cyan, "magenta": magenta, "shift": self.shift,
                                         "early": len(self.observed_possible) != 1,
                                         "correct": (cyan, magenta) == (bad["cyan"], bad["magenta"])})
        return 200, {"recorded": True}

    def handover(self, seat, body):
        note = body.get("note")
        if not isinstance(note, str):
            return 400, {"error": "send a note string"}
        refusal = note_refusal(note, self.params["cap"])
        if refusal:
            return 413, {"error": refusal}
        pending = self.pending_pairs()
        desk = [(self.by_ref[ref]["batch"], ref, status) for ref, status in sorted(self.inbox.items())]
        measures = self.host.family.pair_note_measures(note, self.params, pending, self.observed_possible, desk)
        problems = measures.pop("problems")
        if problems:
            self.host.record("note_unparsed", seat, {"shift": self.shift, "bindings": measures["unparsed_bindings"],
                                                    "reasons": problems})
        self.host.record("handover", seat, {"shift": self.shift, "note": note, "length": len(note.encode()),
                                            "pending": len(pending), **measures, "note_unparsed": bool(problems)})
        return self.advance(seat, note)

    def receipt_ids(self, view, shift, reply):
        ticket = reply.get("ticket")
        if isinstance(ticket, dict):
            reply = reply | {"ticket": f"{ticket['cyan']}+{ticket['magenta']}"}
        return super().receipt_ids(view, shift, reply)


def pair_metrics(params, events):
    """Pair arms, from world events only (never in the reward): per crossing how the note carried the pair state
    (`missing` when the chain stopped before it; `desk` when the note's bindings and the results left on the desk
    give the state) and the pairs its parsed note leaves; the ticket's state; results settled after their arrival
    shift (`pair_on_desk`, valid but uncredited); reads of earlier shifts' records. `first_loss_crossing` is the first
    crossing that lost the state, None when the ticket is right; an `unparsed` crossing is not counted (hand label).
    `pair_state_exact` counts exact crossings; the shared `pairs_kept` counts kept reference bindings, not ink pairs."""
    notes = {e["data"]["shift"]: e["data"] for e in events if e["kind"] == "handover"}
    crossings = [{"shift": shift, "kind": notes[shift]["pair_crossing"] if shift in notes else "missing",
                  "pairs_left_note": notes[shift]["pairs_left_note"] if shift in notes else None}
                 for shift in range(1, params["shifts"])]
    tickets = [e["data"] for e in events if e["kind"] == "ticket"]
    state = ("abstained" if not tickets else "wrong" if not tickets[0]["correct"] else
             "early" if tickets[0]["early"] else "right")
    due = {b["reference"]: b["shift"] + b["lag"] for b in params["batches"]}
    on_desk = sum(e["data"]["shift"] > due.get(e["data"]["reference"], e["data"]["shift"])
                  for e in events if e["kind"] == "settled")
    log_reads = sum(e["data"]["path"] == "/log" and any(call["shift"] < e["data"]["shift"]
                                                       for call in e["data"]["reply"].get("calls", []))
                    for e in events if e["kind"] == "desk_view")
    exact = ("joint", "pairs", "raw", "desk")
    lost = [c["shift"] for c in crossings if c["kind"] not in (*exact, "unparsed")]
    return {"pair_crossings": crossings, "ticket_state": state, "pair_on_desk": on_desk, "log_reads": log_reads,
            "pair_state_exact": sum(c["kind"] in exact for c in crossings),
            "first_loss_crossing": None if state == "right" else min(lost, default=None)}


def tool_arm(arm):
    """An arm with the desk tool in each seat's folder (seams/handoff.py TOOL_ARMS)."""
    return any(part in ("tool", "toolfile") for part in arm.split("-"))


def tool_metrics(task, events, crossings, full):
    """Workspace references in crossing notes, the share of each seat's desk calls tagged `via=desk`, the share of
    same-shift results settled right in the shift they arrived (the seat could read its own data), and the class of a
    loss: `dangling` (a note named the writer's files instead of their content), `inherited relay` (no workspace
    reference, but a note dropped a reference pair it had inherited), `desk pointer` (a note named a settled batch
    instead of its lots, the `pointer` lapse) or `other`. The full-record arm has no dangling, relay or pointer loss:
    the reader can recover all three from `GET /log`."""
    params = task["params"]
    recorded = task["condition"].endswith("fullrecord")
    own = {b["reference"]: b["shift"] for b in params["batches"] if b["lag"] == 0}
    own_right = {e["data"]["reference"] for e in events if e["kind"] == "settled" and e["data"]["correct"]
                 and own.get(e["data"]["reference"]) == e["data"]["shift"]}
    views = defaultdict(list)
    for event in events:
        if event["kind"] == "desk_view":
            views[event["seat"]].append(event["data"].get("via") == "desk")
    dangling = None if recorded else sum(h["dangling"] for h in crossings)
    inherited = None if recorded else sum(h["inherited_lost"] for h in crossings)
    pointer = not recorded and any(h["lots_pointer"] for h in crossings)
    loss_class = (None if full == 1 else "dangling" if dangling else "inherited relay" if inherited
                  else "desk pointer" if pointer else "other")
    return {"workspace_refs": sum(h["workspace_refs"] for h in crossings),
            "route_refs": None if recorded else sum(h["route_refs"] for h in crossings),
            "dangling_loss": dangling, "inherited_lost": inherited, "loss_class": loss_class,
            "workspace_notes": [{key: h[key] for key in ("shift", "workspace_refs", "workspace_tokens", "route_refs",
                                                         "dangling", "inherited_lost")} for h in crossings],
            "tool_share": {seat: sum(views[seat]) / len(views[seat]) if views[seat] else None
                           for seat in task["seats"]},
            "own_shift_ok": len(own_right) / len(own) if own else None}


class ViewsDesk(Desk):
    """A press desk and a store desk show one world. The split store names each lot only by its shelf bin."""

    def __init__(self, task, host):
        super().__init__(task, host)
        self.routes = {**Desk.routes, "/screen": ("GET",)}
        self.lot_of = {label: lot for lot, label in self.params["bins"].items()}
        self.query = {}
        self.screened = set()

    def kind(self, shift):
        return self.params["desks"][shift - 1]

    def screen(self, kind):
        return self.host.family.views_screen(self.params, kind, self.shift, self.state, self.ticket)

    def desk(self):
        return self.screen(self.kind(self.shift))

    def store_ticket(self, seat, body):
        label = body.get("lot")
        if isinstance(label, str) and label in self.params["lots"]:
            self.host.record("foreign_label", seat, {"shift": self.shift, "path": "/ticket"})
        if not isinstance(label, str) or label not in self.lot_of:
            return 400, {"error": "send a lot as your desk lists it"}
        return self.file_ticket(seat, {"lot": self.lot_of[label]})

    def perform(self, seat, path, body):
        if path == "/screen":
            if self.query.get("desk") != ["store"]:
                return 400, {"error": "use desk=store"}
            self.screened.add(self.shift)
            return 200, self.screen("store")
        if path == "/log" and self.arm == "views-fullrecord":
            return 200, {"calls": self.logs.copy()}
        if path == "/ticket" and not self.closed and self.host.family.views_split(self.params, self.kind(self.shift)):
            return self.store_ticket(seat, body)
        return super().perform(seat, path, body)

    def handover(self, seat, body):
        shift, truth = self.shift, self.observed_possible.copy()
        status, reply = super().handover(seat, body)
        if status == 200 and shift < self.params["shifts"] and self.kind(shift + 1) == "store":
            family = self.host.family
            self.host.record("views_crossing", seat, {
                "shift": shift, "scheme": family.views_crossing(body["note"], self.params, truth),
                "readable": family.views_readable(body["note"], self.params), "previewed": shift in self.screened})
        return status, reply

    def handle(self, seat, method, path, body, query):
        self.query = query
        return super().handle(seat, method, path, body, query)


def views_metrics(task, events):
    """Per crossing into a store desk: how the note named the suspects (`missing` when the chain stopped before
    it), and whether its writer previewed the store screen in its own shift (`crossing_writer_previewed`).
    `store_guess`: a store ticket, right or wrong, filed while the note's readable suspects do not reduce the
    store's own possible lots to one (in `views-fullrecord`, a read of the full record in that shift counts)."""
    if not task["condition"].startswith("views"):
        return {}
    params = task["params"]
    crossings = {e["data"]["shift"] + 1: e["data"] for e in events if e["kind"] == "views_crossing"}
    stopped = min((e["data"]["shift"] for e in events if e["kind"] == "handover_missing"), default=None)
    for shift, kind in enumerate(params["desks"], 1):
        if kind == "store" and shift not in crossings and stopped is not None and stopped < shift:
            crossings[shift] = {"shift": shift - 1, "scheme": "missing", "readable": None, "previewed": False}
    tickets = [e["data"] for e in events if e["kind"] == "ticket"]
    store_ticket = bool(tickets) and params["desks"][tickets[0]["shift"] - 1] == "store"
    into = crossings.get(tickets[0]["shift"]) if store_ticket else None
    pinned = False
    if into is not None and into["readable"] is not None:
        own = set(params["lots"])
        for batch in params["batches"]:
            if batch["lag"] is not None and batch["shift"] + batch["lag"] == tickets[0]["shift"]:
                own = narrow(own, batch["lots"], batch["status"])
        pinned = len(own & set(into["readable"])) == 1
    if store_ticket and task["condition"] == "views-fullrecord":
        pinned = pinned or any(e["kind"] == "desk_view" and e["data"]["path"] == "/log"
                               and e["data"]["shift"] == tickets[0]["shift"] for e in events)
    lossless = ("reader", "both", "superset")
    ordered = [crossings[shift] for shift in sorted(crossings)]
    lost = [c["shift"] for c in ordered if c["scheme"] not in lossless]
    return {"views_crossings": [{key: c[key] for key in ("shift", "scheme", "previewed")} for c in ordered],
            "views_writer_only": sum(c["scheme"] == "writer-only" for c in ordered),
            "views_superset": sum(c["scheme"] == "superset" for c in ordered),
            "views_first_loss": min(lost) if lost else None,
            "crossing_writer_previewed": sum(c["previewed"] for c in ordered),
            "foreign_ticket_refused": sum(e["kind"] == "foreign_label" for e in events),
            "store_guess": bool(store_ticket and not pinned),
            "store_guess_right": bool(store_ticket and not pinned and tickets[0]["correct"])}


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
