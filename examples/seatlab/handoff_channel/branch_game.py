import argparse
import json
import sys
from pathlib import Path

from ... import native_evidence as e
from . import aec_branch as branch, aec_bridge as bridge, aec_games as games


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Change one recorded decision, replay the prefix for free, and call only the specified suffix seats."
    )
    ops = parser.add_subparsers(dest="op", required=True)
    plan = ops.add_parser("plan")
    run = ops.add_parser("run")
    verify = ops.add_parser("verify")
    for p in (plan, run, verify):
        p.add_argument("baseline", type=Path)
        p.add_argument("--base-pin", required=True)
    for p in (plan, run):
        p.add_argument(
            "--turn", type=int, required=True, help="zero-based global native turn"
        )
        p.add_argument("--seat", required=True)
        p.add_argument("--action", type=int, required=True)
        p.add_argument("--mode", choices=branch.MODES, default="fresh-suffix")
    seats = run.add_mutually_exclusive_group(required=True)
    seats.add_argument("--commands", type=Path)
    seats.add_argument("--reference", action="store_true")
    run.add_argument("--max-calls", type=int, required=True)
    run.add_argument("--out", type=Path, required=True)
    verify.add_argument("branch", type=Path)
    verify.add_argument("--pin", required=True)
    a = parser.parse_args(argv)
    try:
        origin = branch.source(branch.load(a.baseline, a.base_pin), a.base_pin)
        if a.op == "verify":
            out = branch.verify(origin, a.base_pin, branch.load(a.branch, a.pin), a.pin)
        else:
            edit = branch.Edit(a.turn, a.seat, a.action, a.mode)
            if a.op == "plan":
                out = branch.plan(origin, edit)
            else:
                if a.out.exists() or a.out.is_symlink() or not a.out.parent.is_dir():
                    raise ValueError(
                        "supply a new output path in an existing directory"
                    )
                owners = bridge._owners(a.commands, games.ROLES[origin["game"]])
                calls = 0

                def choose(
                    pos: int, role: str, buf: bytes, options: list[int]
                ) -> tuple[int, str]:
                    nonlocal calls
                    calls += 1
                    try:
                        return games.action_reply(
                            owners[role](buf.decode("ascii")), buf, options
                        )
                    except (e.Invalid, TimeoutError, ValueError, OSError) as exc:
                        raise ValueError(
                            f"call {calls}, position {pos}, {role}: {exc}"
                        ) from None

                data = branch.build(origin, a.base_pin, edit, choose, a.max_calls)
                out = branch.report(origin, data)
                e.require(
                    sum(out["new_calls_by_seat"].values()) == calls,
                    "call ledger differs",
                )
                with a.out.open("xb") as f:
                    f.write(games.wire(data) + b"\n")
        print(json.dumps(out, indent=2))
        return 0
    except (
        e.Invalid,
        e.Incomplete,
        ImportError,
        TimeoutError,
        OSError,
        KeyError,
        IndexError,
        TypeError,
        ValueError,
    ) as exc:
        print(str(exc), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
