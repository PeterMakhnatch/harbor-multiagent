import argparse
import json
import sys
from pathlib import Path

from ... import native_evidence as evidence
from .limits import MAX_SYMBOLS
from .panel import analyze, load


def sizes(text: str) -> tuple[int, ...]:
    try:
        result = tuple(map(int, text.split(",")))
    except ValueError:
        result = ()
    if (
        not result
        or len(result) > MAX_SYMBOLS
        or len(set(result)) != len(result)
        or any(not 1 <= v <= MAX_SYMBOLS for v in result)
    ):
        raise argparse.ArgumentTypeError(
            f"expected unique symbol counts in 1..{MAX_SYMBOLS}, separated by commas"
        )
    return result


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Check whether an evaluation really requires communication between two seats."
    )
    parser.add_argument(
        "--symbols",
        type=sizes,
        default=(1, 2, 3, 4, 6),
        help="number of distinct messages, not bits",
    )
    parser.add_argument(
        "--require-communication",
        action="store_true",
        help="exit 1 unless a message is necessary and sufficient to win every case",
    )
    source = parser.add_mutually_exclusive_group()
    source.add_argument(
        "--split",
        choices=("shortcut", "balanced"),
        help="audit a constructed native split instead of the full panel",
    )
    source.add_argument(
        "--split-file",
        type=Path,
        help="audit a JSON file assigning every world to train or holdout",
    )
    sub = parser.add_subparsers(dest="task", required=True)
    sub.add_parser("supply").add_argument("--revised-only", action="store_true")
    sub.add_parser("dispatch")
    sub.add_parser("file").add_argument("panel", type=Path)
    args = parser.parse_args(argv)
    try:
        if args.task == "supply":
            from .native import supply_study

            study = supply_study(args.revised_only)
        elif args.task == "dispatch":
            from .native import dispatch_study

            study = dispatch_study()
        else:
            study = load(args.panel)
        if args.split is not None or args.split_file is not None:
            from . import splits

            training = (
                splits.load(args.split_file, study.panel)
                if args.split_file is not None
                else splits.native(study, args.task, args.split)
            )
            result = splits.diagnose(study, training, args.symbols)
            passes = result["both_halves_require_communication"]
        else:
            result = analyze(study, args.symbols)
            passes = result["communication_required_and_sufficient"]
    except (
        OSError,
        ValueError,
        RecursionError,
        evidence.Invalid,
        evidence.Incomplete,
    ) as exc:
        print(str(exc), file=sys.stderr)
        return 2
    print(json.dumps(result, indent=2, allow_nan=False))
    return 1 if args.require_communication and not passes else 0


if __name__ == "__main__":
    raise SystemExit(main())
