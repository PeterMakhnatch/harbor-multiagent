import argparse
import json
import sys
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

from ... import native_evidence as e
from . import aec_branch as branch, aec_games as games, aec_session as session


@dataclass(frozen=True, slots=True)
class Decision:
    global_turn: int
    local_turn: int
    role: str
    action: int
    wire: bytes


def decisions(episode: e.Record) -> list[Decision]:
    turns = episode["turns"]
    result: list[Decision] = []
    counts: Counter[str] = Counter()

    def take(pos: int, role: str, wire: bytes, legal: list[int]) -> tuple[int, str]:
        e.require(pos < len(turns), "missing recorded move for a native actor")
        row = turns[pos]
        pin = games.digest(wire)
        action = row["action"]
        e.require(
            row["seat"] == role
            and pin == row["input_sha256"]
            and type(action) is int
            and action in legal,
            "role, actor input or legal action differs",
        )
        result.append(Decision(pos, counts[role], role, action, wire))
        counts[role] += 1
        return action, pin

    derived, _ = session.episode(
        episode["game"], episode["profile"], episode["seed"], take
    )
    e.require(e.same(episode, derived), "recorded episode differs from native game")
    return result


def changes(before: bytes, after: bytes) -> list[e.Record]:
    left = e.strict_object(before, "original actor input")
    right = e.strict_object(after, "branch actor input")
    e.require(
        left.keys() == right.keys()
        and all(e.same(left[k], right[k]) for k in ("schema", "game", "seat")),
        "frames belong to different players or worlds",
    )
    result = []
    for key in sorted(left["observation"].keys() | right["observation"].keys()):
        a, b = left["observation"], right["observation"]
        if key not in a or key not in b or not e.same(a[key], b[key]):
            result.append(
                {
                    "field": "observation." + key,
                    "original": a.get(key),
                    "branch": b.get(key),
                }
            )
    if not e.same(left["legal_actions"], right["legal_actions"]):
        result.append(
            {
                "field": "legal_actions",
                "original": left["legal_actions"],
                "branch": right["legal_actions"],
            }
        )
    return result


def difference(base: e.Record, altered: e.Record, role: str) -> e.Record:
    e.require(role in games.ROLES[base["game"]], "not a role in this game")
    older = [v for v in decisions(base) if v.role == role]
    rows = list(
        zip(decisions(altered["episode"]), altered["source_by_live_turn"], strict=True)
    )
    newer = [(d, src) for d, src in rows if d.role == role]
    delta = []
    elected = []
    observed = []
    for i in range(max(len(older), len(newer))):
        prior = older[i] if i < len(older) else None
        now, src = newer[i] if i < len(newer) else (None, None)
        if now is None or prior is None:
            delta.append(
                {
                    "seat_turn": i,
                    "status": "not_reached_in_branch"
                    if now is None
                    else "only_reached_in_branch",
                    "original_turn": prior.global_turn if prior else None,
                    "branch_turn": now.global_turn if now else None,
                    "original_action": prior.action if prior else None,
                    "branch_action": now.action if now else None,
                    "source": src,
                }
            )
            continue
        fields = changes(prior.wire, now.wire)
        different = prior.action != now.action
        if fields:
            observed.append(i)
        if different:
            elected.append(i)
        if fields or different:
            delta.append(
                {
                    "seat_turn": i,
                    "status": "compared",
                    "original_turn": prior.global_turn,
                    "branch_turn": now.global_turn,
                    "original_action": prior.action,
                    "branch_action": now.action,
                    "source": src,
                    "fields": fields,
                }
            )
    return {
        "role": role,
        "original_decisions": len(older),
        "branch_decisions": len(newer),
        "compared_decisions": min(len(older), len(newer)),
        "changed_actor_inputs": len(observed),
        "first_changed_input": next(iter(observed), None),
        "changed_actions_on_matched_turns": len(elected),
        "first_changed_action": next(iter(elected), None),
        "new_calls": sum(src == "new_call" for _, src in newer),
        "rows": delta,
    }


def main() -> int:
    p = argparse.ArgumentParser(
        description="Compare the two actual private interfaces for one player. Do not expose evaluator-only rewards or the other player’s view. Numbers in first_changed_input and first_changed_action are zero-based local turns."
    )
    p.add_argument("baseline", type=Path)
    p.add_argument("branch", type=Path)
    p.add_argument("--base-pin", required=True)
    p.add_argument("--pin", required=True)
    p.add_argument("--seat", required=True)
    p.add_argument(
        "--all",
        action="store_true",
        help="show each changed or newly reached decision instead of just the first",
    )
    a = p.parse_args()
    try:
        base = branch.source(branch.load(a.baseline, a.base_pin), a.base_pin)
        new = branch.load(a.branch, a.pin)
        branch.verify(base, a.base_pin, new, a.pin)
        report = difference(base, new, a.seat)
        if not a.all:
            report["rows"] = report["rows"][:1]
        print(json.dumps(report, indent=2, allow_nan=False))
        return 0
    except (
        e.Invalid,
        e.Incomplete,
        OSError,
        ValueError,
        TypeError,
        KeyError,
        ImportError,
        IndexError,
    ) as exc:
        print(str(exc), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
