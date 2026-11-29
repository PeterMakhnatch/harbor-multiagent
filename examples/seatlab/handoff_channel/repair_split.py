import argparse
import json
import sys
from hashlib import sha256
from pathlib import Path

from ... import native_evidence as e
from . import balance_flow, native, splits
from .limits import Panel
from .panel import Study, load, packet


def _sides(panel: Panel, train: frozenset[str]) -> e.Record:
    return {
        name: splits._side(
            Panel([c for c in panel.cases if (c.label in train) == member])
        )
        for name, member in (("train", True), ("holdout", False))
    }


def propose(
    study: Study, original: frozenset[str], maximum: int | None
) -> tuple[e.Record, frozenset[str]]:
    p = study.panel
    half = len(p.cases) // 2
    if maximum is None:
        maximum = half - 1
    if type(maximum) is not int or not 0 <= maximum < half:
        raise ValueError(
            "the silent score limit must be nonnegative and strictly below the new half size"
        )
    selected = balance_flow.repair(p, original)
    before, after = _sides(p, original), _sides(p, selected)
    delta = half - len(original)
    removed = max(
        0,
        before["train"]["receiver_only"] - maximum,
        before["holdout"]["receiver_only"] - maximum - delta,
        -delta,
    )
    lower_bound = 2 * removed + delta
    moved = len(original ^ selected)
    joint = p.joint()
    study.check(joint)
    channels = {}
    for name, symbols in study.channels.items():
        rule = p.fixed(symbols)
        study.check(rule)
        channels[name] = rule.score
    accepted = joint.score == len(p.cases) and all(
        side["receiver_only"] <= maximum for side in after.values()
    )
    if accepted and moved < lower_bound:
        raise RuntimeError("repair moved fewer worlds than its necessary lower bound")
    result = {
        "schema": "seatlab.one-way-channel-split-repair/v1",
        "worlds": len(p.cases),
        "silent_limit_per_half": maximum,
        "before": before,
        "after": after,
        "unchanged_worlds": len(p.cases) - moved,
        "moved_worlds": moved,
        "silent_gate_move_lower_bound": lower_bound,
        "fewest_moves_even_without_balance_constraints": accepted
        and lower_bound == moved,
        "both_views": joint.score,
        "one_policy_on_all_worlds_by_channel": channels,
        "stock_reward_check": study.native_rewards is not None,
        "accepted": accepted,
    }
    return result, selected


def _archive(path: Path, pin: str | None, train: frozenset[str]) -> e.Record:
    from . import pack_results

    data = e.read_bytes(path.parent, (path.name,), 2 << 20)
    if pin is not None and pin != "sha256:" + sha256(data).hexdigest():
        raise ValueError("wrong archived native results")
    parsed = e.strict_object(data, "native Dispatch cohort")
    if data != packet(parsed) + b"\n":
        raise ValueError("the native receipt must use its canonical encoding")
    return pack_results.reassign(parsed, train)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Repair a finite two-seat benchmark split before running agents. Publish no split unless its score checks pass."
    )
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--split", choices=("shortcut", "balanced"))
    source.add_argument("--split-file", type=Path)
    parser.add_argument(
        "--max-silent",
        type=int,
        help="maximum silent wins permitted in each new half; default: half size minus one",
    )
    parser.add_argument(
        "--out", type=Path, required=True, help="new split file; never overwrites"
    )
    parser.add_argument(
        "--native-receipt",
        type=Path,
        help="re-tabulate an existing complete stock Dispatch cohort, without reruns",
    )
    parser.add_argument(
        "--receipt-pin", help="expected sha256:... of the native receipt"
    )
    task = parser.add_subparsers(dest="task", required=True)
    task.add_parser("dispatch")
    task.add_parser("supply").add_argument("--revised-only", action="store_true")
    task.add_parser("file").add_argument("panel", type=Path)
    args = parser.parse_args(argv)
    try:
        if (
            args.native_receipt is not None
            and args.task != "dispatch"
            or args.receipt_pin is not None
            and args.native_receipt is None
        ):
            raise ValueError(
                "use the native receipt options with a Dispatch receipt only"
            )
        if args.task == "dispatch":
            study = native.dispatch_study()
        elif args.task == "supply":
            study = native.supply_study(args.revised_only)
        else:
            study = load(args.panel)
        train = (
            splits.load(args.split_file, study.panel)
            if args.split_file
            else splits.native(study, args.task, args.split)
        )
        report, chosen = propose(study, train, args.max_silent)
        if report["accepted"]:
            split = {
                "schema": splits.SCHEMA,
                "train": sorted(chosen),
                "holdout": sorted(
                    c.label for c in study.panel.cases if c.label not in chosen
                ),
            }
            report["split_sha256"] = sha256(packet(split)).hexdigest()
            if args.native_receipt:
                report["recorded_teams"] = _archive(
                    args.native_receipt, args.receipt_pin, chosen
                )
            with args.out.open("xb") as dest:
                dest.write(packet(split) + b"\n")
        print(json.dumps(report, indent=2, allow_nan=False))
        return 0 if report["accepted"] else 1
    except (
        OSError,
        ValueError,
        KeyError,
        TypeError,
        RecursionError,
        e.Invalid,
        e.Incomplete,
    ) as err:
        print(str(err), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
