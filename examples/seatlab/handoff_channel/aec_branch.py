from collections import Counter
from dataclasses import dataclass
from pathlib import Path

from ... import native_evidence as e
from . import aec_games as games, aec_receipt as harbor, aec_session as session

SCHEMA = "seatlab.aec-decision-branch/v1"
MODES = ("fresh-suffix", "same-history", "same-frame")
ORIGINS = ("recorded_prefix", "changed_action", "recorded_response", "new_call")


def load(path: Path, pin: str) -> e.Record:
    raw = e.read_bytes(path.parent, (path.name,), 1 << 20)
    e.require(games.digest(raw) == pin, "input file does not match its pin")
    return e.strict_object(raw, "pinned episode")


def source(data: e.Record, pin: str) -> e.Record:
    e.require(
        harbor.signature(data) == pin, "baseline is not the pinned canonical receipt"
    )
    if data.get("schema") == harbor.SCHEMA:
        harbor.verify(data, pin)
        return data["episode"]
    return session.replay(data)[0]


@dataclass(frozen=True, slots=True)
class Edit:
    turn: int
    seat: str
    action: int
    mode: str

    def fields(self) -> e.Record:
        return {
            "turn": self.turn,
            "seat": self.seat,
            "action": self.action,
            "mode": self.mode,
        }

    @classmethod
    def parse(cls, v: e.Record) -> "Edit":
        e.require(
            type(v) is dict and v.keys() == {"turn", "seat", "action", "mode"},
            "invalid intervention description",
        )
        return cls(v["turn"], v["seat"], v["action"], v["mode"])


def plan(base: e.Record, edit: Edit) -> e.Record:
    e.require(
        type(edit.turn) is int
        and 0 <= edit.turn < len(base["turns"])
        and type(edit.seat) is str
        and type(edit.action) is int
        and edit.mode in MODES,
        "invalid edit coordinates",
    )
    old = base["turns"][edit.turn]
    e.require(
        old["seat"] == edit.seat
        and old["action"] is not None
        and old["action"] != edit.action,
        "select a different action on a live turn belonging to the named seat",
    )
    _, frame = session.replay(base, inspect_turn=edit.turn)
    assert frame is not None
    e.require(
        edit.action in frame["legal_actions"], "replacement is not legal on this turn"
    )
    prior = sum(r["action"] is not None for r in base["turns"][: edit.turn])
    maximum = games.MAX_STEPS[base["game"]] - len(games.ROLES[base["game"]]) - prior - 1
    return {
        "edit": edit.fields(),
        "original_action": old["action"],
        "actor_input_sha256": old["input_sha256"],
        "legal_actions": frame["legal_actions"],
        "can_replay_before_edit": prior,
        "maximum_new_calls": maximum,
    }


class Lineage:
    def __init__(self, base: e.Record, edit: Edit):
        self.edit = edit
        roles = games.ROLES[base["game"]]
        self.old = {
            r: [v for v in base["turns"] if v["seat"] == r and v["action"] is not None]
            for r in roles
        }
        self.count = {r: 0 for r in roles}
        self.unchanged = {r: True for r in roles}
        self.sources: list[str] = []
        self.call_count = 0

    def decide(
        self,
        pos: int,
        role: str,
        buf: bytes,
        choices: list[int],
        call: session.Choose,
        limit: int,
    ) -> tuple[int, str]:
        i = self.count[role]
        history = self.unchanged[role]
        series = self.old[role]
        old = series[i] if i < len(series) else None
        digest = games.digest(buf)
        match = old is not None and old["input_sha256"] == digest
        if pos < self.edit.turn:
            e.require(
                history and match and old is not None,
                "baseline actor prefix diverged before intervention",
            )
            assert old is not None
            origin = ORIGINS[0]
            action = old["action"]
        elif pos == self.edit.turn:
            e.require(
                role == self.edit.seat
                and history
                and match
                and self.edit.action in choices,
                "intervention does not match the reconstructed native decision",
            )
            origin = ORIGINS[1]
            action = self.edit.action
        elif (
            match
            and old is not None
            and (
                self.edit.mode == "same-frame"
                or (self.edit.mode == "same-history" and history)
            )
        ):
            origin = ORIGINS[2]
            action = old["action"]
        else:
            e.require(
                self.call_count < limit,
                f"limit reached after {self.call_count} suffix calls; no complete branch",
            )
            action, ack = call(pos, role, buf, choices)
            e.require(ack == digest, "suffix actor did not acknowledge its exact input")
            origin = ORIGINS[3]
            self.call_count += 1
        e.require(
            type(action) is int and action in choices,
            "recorded or proposed branch action is not legal",
        )
        self.sources.append(origin)
        self.count[role] += 1
        self.unchanged[role] = bool(
            history and match and old is not None and old["action"] == action
        )
        return action, digest


def build(
    base: e.Record, base_pin: str, edit: Edit, call: session.Choose, limit: int
) -> e.Record:
    p = plan(base, edit)
    e.require(
        type(limit) is int and 0 <= limit <= max(games.MAX_STEPS.values()),
        "invalid maximum suffix calls",
    )
    trace = Lineage(base, edit)

    def action(pos: int, role: str, buf: bytes, allowed: list[int]) -> tuple[int, str]:
        return trace.decide(pos, role, buf, allowed, call, limit)

    branch, _ = session.episode(base["game"], base["profile"], base["seed"], action)
    e.require(
        trace.sources.count("changed_action") == 1,
        "branch ended before the intervention",
    )
    return {
        "schema": SCHEMA,
        "base_sha256": base_pin,
        "edit": edit.fields(),
        "edited_input_sha256": p["actor_input_sha256"],
        "source_by_live_turn": trace.sources,
        "episode": branch,
    }


def verify(base: e.Record, base_pin: str, data: e.Record, pin: str) -> e.Record:
    e.require(
        harbor.signature(data) == pin
        and data.keys()
        == {
            "schema",
            "base_sha256",
            "edit",
            "edited_input_sha256",
            "source_by_live_turn",
            "episode",
        }
        and data["schema"] == SCHEMA
        and data["base_sha256"] == base_pin,
        "branch or baseline pin differs",
    )
    newer = data["episode"]["turns"]
    e.require(
        type(newer) is list and 2 < len(newer) <= games.MAX_STEPS[base["game"]],
        "invalid branch trajectory",
    )

    def recorded(
        pos: int, role: str, buf: bytes, allowed: list[int]
    ) -> tuple[int, str]:
        e.require(
            pos < len(newer) and newer[pos].get("seat") == role,
            "new response missing for the actual native role",
        )
        return newer[pos]["action"], newer[pos]["input_sha256"]

    derived = build(
        base,
        base_pin,
        Edit.parse(data["edit"]),
        recorded,
        max(games.MAX_STEPS.values()),
    )
    e.require(
        e.same(data, derived),
        "branch attribution, actor inputs, native transition or grade differs",
    )
    return report(base, derived)


def report(base: e.Record, data: e.Record) -> e.Record:
    roles = games.ROLES[base["game"]]
    before = {
        r: [t for t in base["turns"] if t["seat"] == r and t["action"] is not None]
        for r in roles
    }
    sources = data["source_by_live_turn"]
    counts = Counter(sources)
    seen = {r: 0 for r in roles}
    calls = dict(seen)
    first_input = dict.fromkeys(roles)
    first_action = dict.fromkeys(roles)
    sequence = (
        (i, t)
        for i, t in enumerate(data["episode"]["turns"])
        if t["action"] is not None
    )
    for (i, t), origin in zip(sequence, sources, strict=True):
        role = t["seat"]
        old = before[role][seen[role]] if seen[role] < len(before[role]) else None
        seen[role] += 1
        calls[role] += int(origin == "new_call")
        if i <= data["edit"]["turn"]:
            continue
        if first_input[role] is None and (
            old is None or t["input_sha256"] != old["input_sha256"]
        ):
            first_input[role] = i
        if first_action[role] is None and (old is None or t["action"] != old["action"]):
            first_action[role] = i
    return {
        "base_sha256": data["base_sha256"],
        "branch_sha256": harbor.signature(data),
        "edit": data["edit"],
        "origin_counts": {k: counts[k] for k in ORIGINS},
        "new_calls_by_seat": calls,
        "first_changed_input_by_seat": first_input,
        "first_downstream_action_change_by_seat": first_action,
        "base_actions_by_seat": base["actions_by_seat"],
        "branch_actions_by_seat": seen,
        "base_returns": base["returns"],
        "branch_returns": data["episode"]["returns"],
    }
