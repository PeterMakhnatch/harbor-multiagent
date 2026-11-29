import argparse
import json
import sys
from pathlib import Path

from ... import native_evidence as evidence
from . import action


def _read(path: Path) -> evidence.Record:
    return evidence.strict_object(
        evidence.read_bytes(path.parent, (path.name,), 512 * 1024), "dispatch JSON"
    )


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(
        description="Check a proposed Dispatch action against the receiver's visible current reports."
    )
    sub = p.add_subparsers(dest="op", required=True)
    use = sub.add_parser(
        "apply", help="emit a native submit action; never contact the world"
    )
    use.add_argument("--view", type=Path, required=True)
    use.add_argument("--draft", type=Path, required=True)
    use.add_argument(
        "--explain",
        action="store_true",
        help="emit the proposed changes and the action instead",
    )
    sub.add_parser("example", help="emit a runnable public view and draft")
    sub.add_parser("packets", help="apply the same check to saved native first actions")
    read = sub.add_parser(
        "audit", help="replay published receiver grades without private replies"
    )
    read.add_argument("--receipt", type=Path)
    read.add_argument("--require-gate", action="store_true")
    args = p.parse_args(argv)
    try:
        code = 0
        if args.op == "apply":
            output, changes = action.apply(_read(args.view), _read(args.draft))
            if args.explain:
                output = {"action": output, "changed": changes}
        elif args.op == "packets":
            from .packets import replay

            output = replay()
        elif args.op == "example":
            from .audit import source

            world = source(6801)
            output = {
                "view": world.view,
                "draft": {
                    "rows": [
                        {
                            "id": i,
                            "bay": next(
                                (b for b in action.BAYS if b not in s.reported),
                                s.favorite,
                            ),
                        }
                        for i, s in world.shipments.items()
                    ]
                },
            }
        else:
            from . import audit

            output = audit.run(
                args.receipt or audit.SAVED, bundled=args.receipt is None
            )
            if not output["complete"]:
                code = 3
            elif args.require_gate and not output["gate"]:
                code = 1
    except (
        OSError,
        ValueError,
        RecursionError,
        evidence.Invalid,
        evidence.Incomplete,
    ) as exc:
        print(str(exc), file=sys.stderr)
        return 2
    print(json.dumps(output, indent=2, allow_nan=False))
    return code


if __name__ == "__main__":
    raise SystemExit(main())
