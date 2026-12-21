import json
import math
import os
import stat
import tempfile
from pathlib import Path
from typing import IO, BinaryIO


_MAX_RECORDING_BYTES = 256 * 1024 * 1024


def _validate_timestamp(value: object) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError("Timestamp must be a finite number")
    try:
        finite = math.isfinite(value)
    except OverflowError as exc:
        raise ValueError("Timestamp must be a finite number") from exc
    if not finite:
        raise ValueError("Timestamp must be a finite number")
    return value


def _validate_recording(info: os.stat_result) -> None:
    if not stat.S_ISREG(info.st_mode):
        raise ValueError("Recording path must be a regular file")
    if info.st_size > _MAX_RECORDING_BYTES:
        raise ValueError("Recording exceeds the 256 MiB marker merge limit")


def _open_recording(path: str | bytes, flags: int) -> int:
    return os.open(
        path, flags | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_NOFOLLOW", 0)
    )


class AsciinemaHandler:
    """
    Handles operations related to asciinema recordings, including marker management.
    """

    def __init__(self, markers: list[tuple[float, str]], recording_path: Path):
        """
        Initialize the AsciinemaHandler.

        Args:
            markers: List of tuples containing (timestamp, label) for each marker
            recording_path: Path to the asciinema recording file
        """
        for marker in markers or []:
            try:
                timestamp, _ = marker
            except (TypeError, ValueError) as exc:
                raise ValueError("Marker must be a (timestamp, label) pair") from exc
            _validate_timestamp(timestamp)
        self._markers = sorted(markers, key=lambda x: x[0]) if markers else []
        self._recording_path = recording_path

    def merge_markers(self) -> None:
        """
        Merge asciinema markers into a recording.

        Inserts marker events into an asciinema recording file at specified timestamps.
        Markers are added as special events with type 'm' in the recording format.
        The original recording is preserved until the merge is successful.

        In the future Asciinema might support adding markers via RCP:
        https://discourse.asciinema.org/t/add-markers-with-title-from-cli/861
        """
        if not self._markers:
            return

        try:
            _validate_recording(self._recording_path.lstat())
            input_file = open(self._recording_path, "rb", opener=_open_recording)
        except (FileNotFoundError, NotADirectoryError):
            return

        temp_path = None
        try:
            with input_file:
                original_stat = os.fstat(input_file.fileno())
                _validate_recording(original_stat)
                with tempfile.NamedTemporaryFile(
                    mode="w",
                    encoding="utf-8",
                    errors="surrogateescape",
                    newline="",
                    dir=self._recording_path.parent,
                    delete=False,
                ) as output_file:
                    temp_path = Path(output_file.name)
                    self._write_merged_recording(
                        input_file, output_file.file, original_stat.st_size
                    )
                    if hasattr(os, "fchmod"):
                        os.fchmod(output_file.fileno(), original_stat.st_mode & 0o777)
                current_stat = self._recording_path.lstat()
                if (
                    not os.path.samestat(original_stat, current_stat)
                    or original_stat.st_size != current_stat.st_size
                    or original_stat.st_mtime_ns != current_stat.st_mtime_ns
                ):
                    raise ValueError("Recording changed while merging markers")
            temp_path.replace(self._recording_path)
        except BaseException:
            if temp_path is not None:
                temp_path.unlink(missing_ok=True)
            raise

    def _write_merged_recording(
        self, input_file: BinaryIO, output_file: IO[str], remaining: int
    ) -> None:
        """
        Write a new recording file with markers merged in at the correct timestamps.
        """
        marker_index = 0

        line = ""
        is_header = True
        while remaining:
            raw_line = input_file.readline(remaining)
            if not raw_line:
                raise ValueError("Recording changed while merging markers")
            remaining -= len(raw_line)
            line = raw_line.decode("utf-8", errors="surrogateescape")
            if is_header:
                output_file.write(line)
                is_header = False
            else:
                marker_index = self._process_recording_line(
                    line, output_file, marker_index
                )

        if input_file.read(1):
            raise ValueError("Recording changed while merging markers")

        # Separate remaining markers from an unterminated final line.
        if marker_index < len(self._markers) and line and not line.endswith("\n"):
            output_file.write("\n")
        for index in range(marker_index, len(self._markers)):
            self._write_marker(output_file, self._markers[index])

    def _process_recording_line(
        self,
        line: str,
        output_file: IO[str],
        marker_index: int,
    ) -> int:
        """Process a single line from the recording, inserting markers as needed."""
        if not line.startswith("["):
            output_file.write(line)
            return marker_index

        try:
            data = json.loads(line)
            timestamp = _validate_timestamp(data[0])
        except (ValueError, IndexError, TypeError, RecursionError):
            output_file.write(line)
            return marker_index

        # Insert any markers that should appear before this timestamp
        while (
            marker_index < len(self._markers)
            and self._markers[marker_index][0] <= timestamp
        ):
            self._write_marker(output_file, self._markers[marker_index])
            marker_index += 1

        output_file.write(line)
        return marker_index

    def _write_marker(self, output_file: IO[str], marker: tuple[float, str]) -> None:
        """Write a single marker event to the output file."""
        marker_time, marker_label = marker
        marker_data = [marker_time, "m", marker_label]
        output_file.write(json.dumps(marker_data, allow_nan=False) + "\n")
