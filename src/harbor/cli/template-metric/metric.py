# /// script
# dependencies = []
# ///
# To add a dependency: uv add --script metric.py <dependency>

import argparse
import json
import math
import statistics
from collections.abc import Iterator
from pathlib import Path


def _rewards(input_path: Path) -> Iterator[int | float]:
    with input_path.open("rb") as input_file:
        for line_number, line in enumerate(input_file, start=1):
            try:
                reward = json.loads(line.decode("utf-8"))
            except (ValueError, RecursionError) as e:
                raise ValueError(f"Invalid JSON on line {line_number}: {e}") from e

            if reward is None:
                yield 0
                continue
            if not isinstance(reward, dict) or len(reward) != 1:
                raise ValueError(
                    f"Expected a single-key reward dictionary or null on line {line_number}"
                )
            value = next(iter(reward.values()))
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                raise ValueError(f"Expected a numeric reward on line {line_number}")
            if isinstance(value, float) and not math.isfinite(value):
                raise ValueError(f"Expected finite reward value on line {line_number}")
            yield value


def main(input_path: Path, output_path: Path) -> None:
    try:
        mean = float(statistics.mean(_rewards(input_path)))
    except statistics.StatisticsError:
        mean = 0

    output_path.write_text(json.dumps({"mean": mean}, allow_nan=False))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "-i",
        "--input-path",
        type=Path,
        required=True,
        help="Path to a jsonl file containing rewards, one json object per line.",
    )
    parser.add_argument(
        "-o",
        "--output-path",
        type=Path,
        required=True,
        help="Path to a json file where the metric will be written as a json object.",
    )
    args = parser.parse_args()
    main(args.input_path, args.output_path)
