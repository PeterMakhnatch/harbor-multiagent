import argparse
import json
import sys
from collections import Counter
from pathlib import Path

from ... import native_evidence as e
from . import (
    aec_branch as branch,
    aec_games as games,
    aec_receipt as receipts,
    aec_reference as reference,
    aec_session as session,
    turn_diff,
)
from .farama_runtime import score as scoring

SCHEMA = "seatlab.one-role-substitution/v1"


class Unmatched(Exception):
    def __init__(self, detail: e.Record) -> None:
        super().__init__("the held seat has no recorded answer on this input")
        self.detail = detail


def fixed_reference(
    _pos: int, _role: str, wire: bytes, _choices: list[int]
) -> tuple[int, str]:
    return reference.choose(
        e.strict_object(wire, "reference player input")
    ), games.digest(wire)


def substitute(
    original: e.Record, pin: str, role: str, actor: session.Choose
) -> e.Record:
    e.require(
        original.get("schema") == receipts.SCHEMA, "supply a native Harbor source"
    )
    base = branch.source(original, pin)
    roles = games.ROLES[base["game"]]
    e.require(role in roles, "replacement seat does not belong to this game")
    held = next(r for r in roles if r != role)
    old = {r: [] for r in roles}
    for d in turn_diff.decisions(base):
        old[d.role].append(d)
    counts: Counter[str] = Counter()
    different = []
    changed_inputs = []
    all_rows = []

    def decide(pos: int, seat: str, wire: bytes, choices: list[int]) -> tuple[int, str]:
        i = counts[seat]
        series = old[seat]
        prior = series[i] if i < len(series) else None
        identical = prior is not None and prior.wire == wire
        ack = games.digest(wire)
        if seat == held:
            if not identical or prior is None:
                reason = (
                    "no_recorded_turn" if prior is None else "private_input_changed"
                )
                keys = (
                    []
                    if prior is None
                    else [r["field"] for r in turn_diff.changes(prior.wire, wire)]
                )
                raise Unmatched(
                    {
                        "role": seat,
                        "game_turn": pos,
                        "seat_turn": i,
                        "reason": reason,
                        "changed_fields": keys,
                        "baseline_sha256": None
                        if prior is None
                        else games.digest(prior.wire),
                        "requested_sha256": ack,
                    }
                )
            selected = prior.action
        else:
            selected, actual = actor(pos, seat, wire, choices)
            e.require(
                actual == ack,
                "replacement policy did not acknowledge its private input",
            )
            if not identical:
                changed_inputs.append(i)
            if prior is None or selected != prior.action:
                different.append(i)
        e.require(
            type(selected) is int and selected in choices,
            "role selected an illegal action",
        )
        counts[seat] += 1
        all_rows.append(
            {
                "turn": pos,
                "seat": seat,
                "seat_turn": i,
                "source": "held_recording" if seat == held else "replacement",
                "input_sha256": ack,
                "action": selected,
            }
        )
        return selected, ack

    result = {
        "schema": SCHEMA,
        "base_pin": pin,
        "game": base["game"],
        "profile": base["profile"],
        "seed": base["seed"],
        "replaced_role": role,
        "held_role": held,
        "original_grade": original["grade"]["reward"],
    }
    out = None
    blocked = None
    try:
        out, _ = session.episode(base["game"], base["profile"], base["seed"], decide)
    except Unmatched as err:
        blocked = err.detail
    result.update(
        status="complete" if out is not None else "new_held_response_required",
        matched_held_inputs=counts[held],
        replacement_decisions=counts[role],
        different_replacement_actions=different,
        different_replacement_inputs=changed_inputs,
        decision_lineage=all_rows,
        blocked=blocked,
        episode=out,
        replacement_grade=scoring.score(original["scenario"], out)["reward"]
        if out is not None
        else None,
    )
    return result


def verify(original: e.Record, pin: str, result: e.Record, result_pin: str) -> e.Record:
    e.require(
        receipts.signature(result) == result_pin
        and result.get("schema") == SCHEMA
        and result.get("base_pin") == pin,
        "wrong substitution or source commitment",
    )
    series = result["decision_lineage"]
    e.require(
        type(series) is list and len(series) <= max(games.MAX_STEPS.values()),
        "invalid decision count",
    )
    moves = [r for r in series if r["source"] == "replacement"]
    at = 0

    def recorded(
        pos: int, seat: str, wire: bytes, choices: list[int]
    ) -> tuple[int, str]:
        nonlocal at
        e.require(at < len(moves), "missing replacement decision")
        r = moves[at]
        at += 1
        e.require(
            r["turn"] == pos and r["seat"] == seat,
            "replacement does not match this turn",
        )
        return r["action"], r["input_sha256"]

    actual = substitute(original, pin, result["replaced_role"], recorded)
    e.require(
        at == len(moves) and e.same(actual, result),
        "role attribution, stop boundary, action or stock score differs",
    )
    return actual


def summary(data: e.Record) -> e.Record:
    return {k: v for k, v in data.items() if k not in ("decision_lineage", "episode")}


def main(argv: list[str] | None = None) -> int:
    from . import branch_native

    p = argparse.ArgumentParser(
        description="Swap one policy in a recorded team. Never invent an action for an unobserved teammate input."
    )
    ops = p.add_subparsers(dest="op", required=True)
    s = ops.add_parser("run")
    s.add_argument("--role", required=True)
    s.add_argument("--out", type=Path, required=True)
    s.add_argument(
        "--commands",
        type=Path,
        help="optional native seat command file; only the replaced role runs. Default: stock reference policy.",
    )
    check = ops.add_parser("verify")
    j = ops.add_parser("job")
    j.add_argument("task", type=Path)
    j.add_argument("--jobs", type=Path, required=True)
    c = ops.add_parser("collect")
    c.add_argument("task", type=Path)
    c.add_argument("job", type=Path)
    c.add_argument("--out", type=Path, required=True)
    m = ops.add_parser("match")
    m.add_argument("--native", type=Path, required=True)
    m.add_argument("--native-pin", required=True)
    s.add_argument(
        "--max-calls",
        type=int,
        help="mandatory for an external agent; never request more than this many replacement replies",
    )
    check.add_argument(
        "--reference",
        action="store_true",
        help="also recompute the local reference policy, not only the recorded actions",
    )
    for q in (s, check, j, c, m):
        q.add_argument("source", type=Path)
        q.add_argument("--source-pin", required=True)
    for q in (check, j, c, m):
        q.add_argument("swap", type=Path)
        q.add_argument("--pin", required=True)
    a = p.parse_args(argv)
    try:
        orig = branch.load(a.source, a.source_pin)
        if a.op == "run":
            if a.out.exists() or a.out.is_symlink() or not a.out.parent.is_dir():
                raise ValueError("supply a new output path in an existing directory")
            call: session.Choose = fixed_reference
            if a.commands:
                from . import aec_bridge

                roles = games.ROLES[orig["scenario"]["game"]]
                e.require(
                    a.role in roles
                    and a.max_calls is not None
                    and 0 <= a.max_calls <= max(games.MAX_STEPS.values()),
                    "an external agent requires a valid --role and --max-calls",
                )
                owner = aec_bridge._owners(a.commands, roles)[a.role]
                used = 0

                def external(
                    pos: int, role: str, wire: bytes, choices: list[int]
                ) -> tuple[int, str]:
                    nonlocal used
                    e.require(
                        used < a.max_calls,
                        "replacement call limit reached; no complete result",
                    )
                    used += 1
                    return games.action_reply(
                        owner(wire.decode("ascii")), wire, choices
                    )

                call = external
            elif a.max_calls is not None:
                raise ValueError("--max-calls is only used with an external command")
            result = substitute(orig, a.source_pin, a.role, call)
            write_new(a.out, result)
            output = {**summary(result), "pin": receipts.signature(result)}
        else:
            result = verify(orig, a.source_pin, branch.load(a.swap, a.pin), a.pin)
            ep = result["episode"]
            output = summary(result)
            if a.op == "verify" and a.reference:
                e.require(
                    e.same(
                        result,
                        substitute(
                            orig, a.source_pin, result["replaced_role"], fixed_reference
                        ),
                    ),
                    "local reference policy differs from these actions",
                )
            if a.op in ("job", "collect", "match"):
                e.require(
                    ep is not None,
                    "unidentified result has no episode or score to confirm",
                )
                if a.op == "job":
                    output = branch_native.job(a.task, a.jobs, ep)
                elif a.op == "collect":
                    native = branch_native.confirm(a.task, a.job, ep)
                    write_new(a.out, native)
                    output = {
                        "native_pin": receipts.signature(native),
                        "reward": native["grade"]["reward"],
                    }
                else:
                    native = branch.load(a.native, a.native_pin)
                    receipts.verify(native, a.native_pin)
                    e.require(
                        native["harbor"]["trial_id"] != orig["harbor"]["trial_id"]
                        and not native["harbor"]["scripted_reference"]
                        and e.same(native["episode"], ep),
                        "confirmation requires a separate, matching Harbor playback",
                    )
                    output = {**output, "confirmed_trial": native["harbor"]["trial_id"]}
        print(json.dumps(output, indent=2, allow_nan=False))
        return 0
    except (
        OSError,
        e.Invalid,
        e.Incomplete,
        ValueError,
        KeyError,
        TypeError,
        IndexError,
        ImportError,
    ) as exc:
        print(str(exc), file=sys.stderr)
        return 2


def write_new(path: Path, obj: e.Record) -> None:
    with path.open("xb") as f:
        f.write(games.wire(obj) + b"\n")


if __name__ == "__main__":
    raise SystemExit(main())
