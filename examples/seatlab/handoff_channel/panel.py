import json
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from ... import native_evidence as evidence
from ...native_evidence import Record
from .limits import MAX_ACTIONS, MAX_ROWS, MAX_SYMBOLS, Case, Panel, Policy

SCHEMA = "seatlab.one-way-channel-panel/v1"


def packet(value: object) -> bytes:
    return json.dumps(
        value, ensure_ascii=True, allow_nan=False, sort_keys=True, separators=(",", ":")
    ).encode("ascii")


@dataclass(frozen=True, slots=True)
class Study:
    panel: Panel
    actions: tuple[str, ...]
    channels: dict[str, list[int]]
    native_rewards: Callable[[Policy], tuple[int, ...]] | None = None

    def check(self, policy: Policy) -> None:
        expected = tuple(
            c.wins[policy.choose(c.receiver, policy.send[c.sender])]
            for c in self.panel.cases
        )
        if (
            sum(c.weight * r for c, r in zip(self.panel.cases, expected, strict=True))
            != policy.score
        ):
            raise ValueError("world rewards disagree with computed policy score")
        if self.native_rewards is not None and self.native_rewards(policy) != expected:
            raise ValueError("native world reward disagrees with computed policy")


def _names(value: object, limit: int) -> bool:
    return (
        isinstance(value, list)
        and 0 < len(value) <= limit
        and all(isinstance(v, str) and 1 <= len(v) <= 64 for v in value)
        and len(set(value)) == len(value)
    )


def load(path: Path) -> Study:
    raw = evidence.read_bytes(path.parent, (path.name,), 4 * 1024 * 1024)
    obj = evidence.strict_object(raw, "one-way channel panel")
    if (
        obj.keys() != {"schema", "actions", "worlds"}
        or obj["schema"] != SCHEMA
        or not _names(obj["actions"], MAX_ACTIONS)
    ):
        raise ValueError("expected a one-way panel with unique named actions")
    worlds = obj["worlds"]
    if not isinstance(worlds, list) or not 1 <= len(worlds) <= MAX_ROWS:
        raise ValueError("invalid number of worlds")
    cases: list[Case] = []
    channels: dict[str, list[int]] = {}
    for raw_world in worlds:
        if not isinstance(raw_world, dict) or raw_world.keys() != {
            "id",
            "sender",
            "receiver",
            "wins",
            "weight",
            "channels",
        }:
            raise ValueError("invalid world fields")
        r: Record = raw_world
        if not isinstance(r["wins"], list) or len(r["wins"]) != len(obj["actions"]):
            raise ValueError("outcome vector must align with actions")
        messages = r["channels"]
        if (
            not isinstance(messages, dict)
            or len(messages) > MAX_SYMBOLS
            or any(not isinstance(k, str) or not 1 <= len(k) <= 64 for k in messages)
        ):
            raise ValueError("invalid channel names")
        if not cases:
            channels = {k: [] for k in sorted(messages)}
        if channels.keys() != messages.keys():
            raise ValueError("named channel missing on a world")
        for k, v in messages.items():
            channels[k].append(v)
        cases.append(
            Case(
                r["id"],
                packet(r["sender"]),
                packet(r["receiver"]),
                tuple(r["wins"]),
                r["weight"],
            )
        )
    return Study(Panel(cases), tuple(obj["actions"]), channels)


def analyze(study: Study, sizes: tuple[int, ...]) -> Record:
    if not sizes or len(sizes) > MAX_SYMBOLS or len(set(sizes)) != len(sizes):
        raise ValueError("give unique channel sizes")
    p = study.panel
    policies = {k: p.best(k) for k in sizes}
    mute = policies[1] if 1 in policies else p.best(1)
    joint = p.joint()
    named = {name: p.fixed(values) for name, values in study.channels.items()}
    for rule in (mute, joint, *policies.values(), *named.values()):
        study.check(rule)
    return {
        "schema": "seatlab.one-way-channel-report/v1",
        "worlds": len(p.cases),
        "total_weight": p.weight,
        "actions": list(study.actions),
        "sender_views": len(p.senders),
        "receiver_views": len(p.receivers),
        "connected_components": sum(1 for _ in p.components()),
        "world_optimal": p.world_optimal,
        "receiver_only": mute.score,
        "both_views": joint.score,
        "best_by_symbols": {str(k): v.score for k, v in policies.items()},
        "fixed_channels": {
            k: {
                "symbols_used": len(set(v.send.values())),
                "best_score": v.score,
                "conflict": p.conflict(v),
            }
            for k, v in named.items()
        },
        "receiver_only_conflict": p.conflict(mute),
        "communication_required_and_sufficient": mute.score < joint.score == p.weight,
        "native_policy_scores_checked": study.native_rewards is not None,
    }
