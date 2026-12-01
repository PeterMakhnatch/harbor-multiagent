"""Command line for the AsynCodeBench adapter."""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Sequence
from pathlib import Path

from asyncodebench_adapter import adapter


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="asyncodebench", description=adapter.__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    inspect = commands.add_parser("inspect", help="summarize the source release")
    inspect.add_argument("--json", action="store_true", help="print the full summary as JSON")
    write = commands.add_parser("generate", help="write Harbor task directories")
    write.add_argument("--protocol", action="append", choices=list(adapter.PROTOCOLS))
    write.add_argument("--task-id", action="append", help="for example cachetools")
    write.add_argument("--out", type=Path, required=True, help="output directory")
    write.add_argument("--overwrite", action="store_true")
    for command in (inspect, write):
        source = command.add_mutually_exclusive_group(required=True)
        source.add_argument("--source", type=Path, help="AsynCodeBench checkout")
        source.add_argument("--fixture-sample", action="store_true", help="bundled sample")
    args = parser.parse_args(argv)
    try:
        release = adapter.load_release(args.source or adapter.FIXTURE_SOURCE)
        if args.command == "generate":
            written = adapter.generate(
                release, args.out, args.protocol, args.task_id, args.overwrite
            )
            print(f"wrote {len(written)} task directories to {args.out}")
        else:
            summary = adapter.summarize(release)
            text = "AsynCodeBench {release_version}: {task_count} tasks, {scenario_count} scenarios"
            print(json.dumps(summary, indent=2) if args.json else text.format(**summary))
    except adapter.AdapterError as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
