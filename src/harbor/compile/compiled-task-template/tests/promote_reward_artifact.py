#!/usr/bin/env python3
"""Validate a numeric JSON artifact and copy it to reward.json."""

from __future__ import annotations

import json
import math
import sys
from pathlib import Path


def _reject_constant(name: str) -> None:
    raise ValueError(f"non-finite JSON constant: {name}")


def main(argv: list[str]) -> int:
    if len(argv) != 3:
        print(
            "Usage: promote_reward_artifact.py <source> <destination>",
            file=sys.stderr,
        )
        return 1

    source = Path(argv[1])
    destination = Path(argv[2])

    if source.is_symlink() or not source.is_file():
        print(f"Missing reward artifact: {source}", file=sys.stderr)
        return 1

    try:
        data = json.loads(source.read_text(), parse_constant=_reject_constant)
    except (OSError, ValueError, TypeError) as exc:
        print(f"Reward artifact is not valid JSON: {source}: {exc}", file=sys.stderr)
        return 1

    if not isinstance(data, dict) or not data:
        print(
            f"Reward artifact must be a non-empty JSON object: {source}",
            file=sys.stderr,
        )
        return 1

    for key, value in data.items():
        if not isinstance(key, str) or not key.strip():
            print(
                f"Reward artifact keys must be non-blank strings: {source}",
                file=sys.stderr,
            )
            return 1
        if (
            isinstance(value, bool)
            or not isinstance(value, (int, float))
            or (isinstance(value, float) and not math.isfinite(value))
        ):
            print(
                f"Reward artifact value for {key!r} must be a finite number: {source}",
                file=sys.stderr,
            )
            return 1

    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_text(json.dumps(data, indent=2, allow_nan=False) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
