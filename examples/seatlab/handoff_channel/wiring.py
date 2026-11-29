import argparse
import json
import sys
from pathlib import Path

from ... import native_evidence as evidence
from . import pack, preflight as pf, preflight_runs as runs
from .panel import packet


def main(argv: list[str] | None = None) -> int:
    cli = argparse.ArgumentParser(
        description="Select the smallest warehouse handoff preflight, or identify an observed fault from native seat decisions."
    )
    ops = cli.add_subparsers(dest="op", required=True)
    ops.add_parser("plan")
    job = ops.add_parser("job")
    collect = ops.add_parser("collect")
    report = ops.add_parser("report")
    for cmd in (job, collect):
        cmd.add_argument("pack", type=Path)
        cmd.add_argument("--pin", required=True)
        cmd.add_argument("--mode", choices=pf.MODES, default="diagnose")
    job.add_argument("--jobs-dir", required=True, type=Path)
    job.add_argument("--inject", choices=pf.CHANNELS)
    collect.add_argument("jobs", nargs="+", type=Path)
    collect.add_argument("--out", required=True, type=Path)
    report.add_argument("receipt", type=Path)
    report.add_argument("--receipt-pin")
    for cmd in (collect, report):
        cmd.add_argument("--require-all-controls", action="store_true")
    args = cli.parse_args(argv)
    code = 0
    try:
        if args.op == "plan":
            result = pf.qualify(pack.manifest("balanced", pack.template()))
        elif args.op == "report":
            raw = evidence.read_bytes(
                args.receipt.parent, (args.receipt.name,), 1 << 20
            )
            if args.receipt_pin and args.receipt_pin != pack._digest(raw):
                raise ValueError("wrong receipt commitment")
            archive = evidence.strict_object(raw, "native preflight")
            if raw != packet(archive) + b"\n":
                raise ValueError("receipt is not canonically encoded")
            result, code = runs.report(archive, all_controls=args.require_all_controls)
        else:
            m, pin = pack.verified(args.pack, args.pin)
            panel = pf.select(pf.orders(m, "train"), args.mode)
            if args.op == "job":
                result = runs.job(args.pack, m, panel, args.jobs_dir, args.inject)
            else:
                if args.out.resolve().is_relative_to(args.pack.resolve()):
                    raise ValueError("store native evidence outside the generated pack")
                archive = runs.collect(args.pack, m, pin, panel, args.jobs)
                result, code = runs.report(
                    archive, all_controls=args.require_all_controls
                )
                with args.out.open("xb") as sink:
                    sink.write(packet(archive) + b"\n")
    except (
        ValueError,
        OSError,
        KeyError,
        TypeError,
        RecursionError,
        evidence.Invalid,
        evidence.Incomplete,
    ) as exc:
        print(str(exc), file=sys.stderr)
        return 2
    print(json.dumps(result, indent=2, allow_nan=False))
    return code


if __name__ == "__main__":
    raise SystemExit(main())
