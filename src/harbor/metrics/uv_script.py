import json
import math
import os
import stat
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any, cast, override

from harbor.metrics.base import BaseMetric

_MAX_OUTPUT_BYTES = 16 * 1024 * 1024
_OUTPUT_OPEN_FLAGS = getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)


def _read_metric_output(
    output_path: Path, directory_fd: int | None, directory_stat: os.stat_result | None
) -> dict[str, float | int]:
    name = output_path if directory_fd is None else output_path.name
    expected = os.stat(name, dir_fd=directory_fd, follow_symlinks=False)
    if not stat.S_ISREG(expected.st_mode):
        raise ValueError("Metric output must be a regular, non-symlink file")

    def open_output(path: str, flags: int) -> int:
        return os.open(path, flags | _OUTPUT_OPEN_FLAGS, dir_fd=directory_fd)

    with open(name, "rb", buffering=0, opener=open_output) as output_file:
        output_stat = os.fstat(output_file.fileno())
        if not os.path.samestat(expected, output_stat) or (
            directory_stat is not None
            and not os.path.samestat(directory_stat, output_path.parent.lstat())
        ):
            raise ValueError("Metric output or its directory changed while opening")

        if output_stat.st_size > _MAX_OUTPUT_BYTES:
            raise ValueError("Metric output exceeds the 16 MiB size limit")
        output_data = output_file.read(output_stat.st_size)
        if len(output_data) != output_stat.st_size or output_file.read(1):
            raise ValueError("Metric output changed size while being read")

    result = json.loads(output_data)
    if not isinstance(result, dict):
        raise ValueError("Metric output must be a JSON object with string keys")

    for key, value in result.items():
        if not isinstance(key, str):
            raise ValueError("Metric output keys must be strings")
        if (
            isinstance(value, bool)
            or not isinstance(value, (int, float))
            or (isinstance(value, float) and not math.isfinite(value))
        ):
            raise ValueError(
                f"Metric value for {key!r} must be a finite number, not a boolean"
            )

    return cast(dict[str, float | int], result)


class UvScript(BaseMetric[dict[Any, Any]]):
    def __init__(self, script_path: Path | str, timeout: float = 300.0):
        self._script_path = Path(script_path)
        if any(
            ord(character) < 32 or 127 <= ord(character) <= 159
            for character in str(script_path)
        ):
            raise ValueError("Script path must not contain control characters")

        try:
            script_stat = self._script_path.stat()
        except (FileNotFoundError, NotADirectoryError) as exc:
            raise FileNotFoundError(
                f"Script file not found: {self._script_path}"
            ) from exc
        if not stat.S_ISREG(script_stat.st_mode):
            raise ValueError(f"Script path must be a regular file: {self._script_path}")

        if (
            isinstance(timeout, bool)
            or not isinstance(timeout, (int, float))
            or not 0 < timeout <= sys.float_info.max
        ):
            raise ValueError("Timeout must be a positive finite number")
        self._timeout = float(timeout)

    def _run_script(self, input_path: Path, output_path: Path) -> None:
        try:
            result = subprocess.run(
                [
                    "uv",
                    "run",
                    str(self._script_path),
                    "-i",
                    str(input_path),
                    "-o",
                    str(output_path),
                ],
                capture_output=True,
                text=True,
                timeout=self._timeout,
            )
        except subprocess.TimeoutExpired as exc:
            raise TimeoutError(
                f"Custom metric script timed out after {self._timeout} seconds"
            ) from exc

        if result.returncode != 0:
            raise RuntimeError(f"Failed to compute custom metric: {result.stderr}")

    @override
    def compute(self, rewards: list[dict[Any, Any] | None]) -> dict[str, float | int]:
        with tempfile.TemporaryDirectory() as temp_dir:
            input_path = Path(temp_dir) / "rewards.jsonl"
            output_path = Path(temp_dir) / "metric.json"
            directory_fd: int | None = None
            directory_stat = None
            if os.open in os.supports_dir_fd and hasattr(os, "O_NOFOLLOW"):
                directory_fd = os.open(
                    temp_dir,
                    os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | os.O_NOFOLLOW,
                )
            else:
                directory_stat = output_path.parent.lstat()

            try:
                with input_path.open("w", encoding="utf-8") as input_file:
                    for reward in rewards:
                        input_file.write(json.dumps(reward, allow_nan=False))
                        input_file.write("\n")

                self._run_script(input_path, output_path)
                return _read_metric_output(output_path, directory_fd, directory_stat)
            finally:
                if directory_fd is not None:
                    os.close(directory_fd)
