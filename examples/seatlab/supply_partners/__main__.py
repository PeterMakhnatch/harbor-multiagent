import argparse
import json
import sys
from pathlib import Path


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Mindustry supply partner benchmark")
    commands = parser.add_subparsers(dest="command", required=True)
    from . import handoff_cli

    handoff_cli.add_commands(
        commands.add_parser("handoff", help="regression-test receivers on fixed sender messages")
    )
    qualify = commands.add_parser(
        "qualify", help="run scripted controls on the real Mindustry engine"
    )
    commands.add_parser(
        "audit",
        help="check every legal native dispatch and the information each role needs",
    )
    register = commands.add_parser(
        "register", help="prepare private native Harbor configs; never launch trials"
    )
    for command in (qualify, register):
        command.add_argument(
            "--case",
            type=int,
            action="append",
            dest="cases",
            metavar="0..53",
            help="repeat to select cases; default: all 54",
        )
    register.add_argument(
        "--first", required=True, type=Path, help="first team's participant file"
    )
    register.add_argument(
        "--second", required=True, type=Path, help="second team's participant file"
    )
    register.add_argument(
        "--out", required=True, type=Path, help="new private study directory"
    )
    collect = commands.add_parser(
        "collect", help="check stock Harbor result directories against the frozen study"
    )
    collect.add_argument("--study", required=True, type=Path)
    collect.add_argument(
        "--pin", required=True, help="registration hash printed by register"
    )
    collect.add_argument(
        "--root",
        type=Path,
        action="append",
        help="trusted native trials root; default: STUDY/trials",
    )
    collect.add_argument(
        "--write-replay", type=Path, help="export portable outcomes to a new file"
    )
    replay = commands.add_parser(
        "replay", help="verify frozen outcome bytes and recompute the panel"
    )
    replay.add_argument("--input", required=True, type=Path)
    replay.add_argument("--pin", required=True, help="outcome hash printed by collect")
    casebook = commands.add_parser(
        "casebook",
        help="show a fixed receiver's physical outcomes from a pinned packet",
    )
    casebook.add_argument("--input", required=True, type=Path)
    casebook.add_argument("--pin", required=True, help="outcome packet SHA-256")
    casebook.add_argument("--receiver", type=int, choices=(0, 1), default=0)
    prepare = commands.add_parser(
        "sender-prepare",
        help="freeze the nine-case sender comparison without running seats",
    )
    prepare.add_argument("--out", required=True, type=Path)
    worklist = commands.add_parser(
        "sender-worklist",
        help="list the 36 eligible first attempts in registered order",
    )
    run = commands.add_parser(
        "sender-run",
        help="run one eligible DeepSeek direct team locally; can spend money",
    )
    run.add_argument("--ticket", required=True)
    report = commands.add_parser(
        "sender-report",
        help="score the fixed receiver and compare gains with repeat noise",
    )
    report.add_argument("--write-replay", type=Path, help="new outcome file to retain")
    report.add_argument(
        "--spend-dir", type=Path, help="existing private direct spend ledger"
    )
    for command in (worklist, run, report):
        command.add_argument("--study", type=Path, required=True)
        command.add_argument("--pin", required=True, help="hash from sender-prepare")
    return parser


def main() -> int:
    args = _parser().parse_args()
    try:
        if args.command == "handoff":
            from . import handoff_cli

            return handoff_cli.execute(args)
        if args.command == "audit":
            from .information import certify
            from .tasklib import runtime

            result = certify(run_batch=runtime.run_batch)
        elif args.command == "collect":
            from .intake import collect

            result = collect(
                args.study,
                args.pin,
                args.root or [args.study / "trials"],
                replay_path=args.write_replay,
            )
        elif args.command == "replay":
            from .replay import load

            result = load(args.input, args.pin)
        elif args.command == "casebook":
            from .casebook import read

            result = read(args.input, args.pin, receiver=args.receiver)
        elif args.command == "sender-prepare":
            from .sender_study import prepare

            result = prepare(args.out)
        elif args.command == "sender-worklist":
            from .sender_run import worklist

            result = worklist(args.study, args.pin)
        elif args.command == "sender-run":
            from .sender_run import run

            result = run(args.study, args.pin, args.ticket)
        elif args.command == "sender-report":
            from .sender_run import report

            result = report(args.study, args.pin, args.write_replay, args.spend_dir)
        else:
            cases = list(range(54)) if args.cases is None else args.cases
            if any(not 0 <= case < 54 for case in cases) or len(set(cases)) != len(
                cases
            ):
                raise ValueError("cases must be distinct integers between 0 and 53")
            if args.command == "qualify":
                from .controls import qualify
                from .tasklib import runtime

                result = qualify(cases, run_batch=runtime.run_batch)
            else:
                from .registration import emit

                result = emit(cases, args.first, args.second, args.out)
        print(json.dumps(result, indent=2, sort_keys=True, allow_nan=False))
        if args.command in ("collect", "replay", "casebook", "sender-report"):
            return int(not result["coverage"]["complete"])
        if args.command == "sender-run":
            return int(
                result["native_error"]
                or not result["two_seats_finished"]
                or not result["native_reward_valid"]
            )
        return int(
            args.command in ("qualify", "audit") and result.get("passed") is not True
        )
    except (OSError, ValueError, RuntimeError) as error:
        print(f"supply_partners: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
