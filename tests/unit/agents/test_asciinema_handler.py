import math
import os
from pathlib import Path

import pytest

from harbor.agents.terminus_2.asciinema_handler import AsciinemaHandler


def test_merge_orders_markers_and_preserves_recording(tmp_path: Path) -> None:
    recording = tmp_path / "recording.cast"
    header = b'{"version": 2}\r\n'
    first_event = '[1, "o", "café"]\r\n'.encode("utf-8")
    last_event = b'[3, "o", "done"]'
    recording.write_bytes(header + first_event + last_event)
    recording.chmod(0o640)
    old_temp = recording.with_suffix(".tmp")
    old_temp.write_bytes(b"unrelated file")

    AsciinemaHandler(
        [
            (4, "last"),
            (1, "first tie"),
            (0.5, "start"),
            (1, "second tie"),
            (2, "middle"),
        ],
        recording,
    ).merge_markers()

    assert recording.read_bytes() == (
        header
        + b'[0.5, "m", "start"]\n'
        + b'[1, "m", "first tie"]\n'
        + b'[1, "m", "second tie"]\n'
        + first_event
        + b'[2, "m", "middle"]\n'
        + last_event
        + b'\n[4, "m", "last"]\n'
    )
    assert old_temp.read_bytes() == b"unrelated file"
    if os.name == "posix":
        assert recording.stat().st_mode & 0o777 == 0o640
    assert set(tmp_path.iterdir()) == {recording, old_temp}


@pytest.mark.parametrize(
    "timestamp",
    [math.nan, math.inf, -math.inf, None, "2", True, False, 2j, [], 10**400],
)
def test_rejects_invalid_marker_timestamp(tmp_path: Path, timestamp) -> None:
    with pytest.raises(ValueError, match="finite number"):
        AsciinemaHandler([(timestamp, "invalid")], tmp_path / "recording.cast")


@pytest.mark.parametrize("marker", [None, (), (1,), (1, "a", "extra")])
def test_rejects_invalid_marker_pair(tmp_path: Path, marker) -> None:
    with pytest.raises(ValueError, match="pair"):
        AsciinemaHandler([marker], tmp_path / "recording.cast")


def test_merge_preserves_invalid_events_without_advancing_markers(
    tmp_path: Path,
) -> None:
    recording = tmp_path / "recording.cast"
    header = b'{"version": 2}\n'
    invalid_events = b"".join(
        [
            b"not JSON\r\n",
            b"[\n",
            b"[]\n",
            b'[null, "o", "null timestamp"]\n',
            b'[{}, "o", "object timestamp"]\n',
            b'[[], "o", "list timestamp"]\n',
            b'["2", "o", "string timestamp"]\n',
            b'[true, "o", "boolean timestamp"]\n',
            b'[NaN, "o", "nan timestamp"]\n',
            b'[Infinity, "o", "infinite timestamp"]\n',
            b'[-Infinity, "o", "negative infinite timestamp"]\n',
            b'[1e400, "o", "overflowed timestamp"]\n',
            b"[" + b"9" * 400 + b', "o", "oversized integer timestamp"]\n',
            b'[\xff, "o", "invalid UTF-8 timestamp"]\r\n',
        ]
    )
    valid_event = b'[3, "o", "valid"]\n'
    recording.write_bytes(header + invalid_events + valid_event)

    AsciinemaHandler([(0.5, "marker")], recording).merge_markers()

    assert recording.read_bytes() == (
        header + invalid_events + b'[0.5, "m", "marker"]\n' + valid_event
    )


def test_missing_recording_and_no_markers_are_noops(tmp_path: Path) -> None:
    recording = tmp_path / "recording.cast"
    AsciinemaHandler([(1, "marker")], recording).merge_markers()
    assert not recording.exists()
    recording.write_bytes(b"unchanged")
    AsciinemaHandler([], recording).merge_markers()
    assert recording.read_bytes() == b"unchanged"
    AsciinemaHandler([], tmp_path).merge_markers()
    assert list(tmp_path.iterdir()) == [recording]


def test_oversized_recording_is_rejected_before_open(tmp_path, monkeypatch) -> None:
    from harbor.agents.terminus_2 import asciinema_handler

    recording = tmp_path / "recording.cast"
    original = b'{"version": 2}\n'
    recording.write_bytes(original)
    monkeypatch.setattr(asciinema_handler, "_MAX_RECORDING_BYTES", len(original) - 1)
    with monkeypatch.context() as patch:
        patch.setattr("builtins.open", lambda *a, **kw: pytest.fail("opened recording"))
        with pytest.raises(ValueError, match="merge limit"):
            AsciinemaHandler([(1, "marker")], recording).merge_markers()
    assert recording.read_bytes() == original
    assert list(tmp_path.iterdir()) == [recording]


@pytest.mark.parametrize("file_type", ["directory", "fifo", "device"])
def test_nonregular_file_rejected_before_open(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, file_type: str
) -> None:
    recording = tmp_path / "recording.cast"
    if file_type == "directory":
        recording.mkdir()
    elif file_type == "fifo":
        if not hasattr(os, "mkfifo"):
            pytest.skip("FIFOs unavailable")
        os.mkfifo(recording)
    else:
        if os.name != "posix":
            pytest.skip("Unix character device unavailable")
        recording.symlink_to(os.devnull)

    def unexpected_open(*args, **kwargs):
        pytest.fail("Nonregular recording opened")

    with monkeypatch.context() as patch:
        patch.setattr("builtins.open", unexpected_open)
        with pytest.raises(ValueError, match="regular file"):
            AsciinemaHandler([(1, "marker")], recording).merge_markers()
    assert list(tmp_path.iterdir()) == [recording]


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="FIFOs unavailable")
def test_file_type_change_during_open_does_not_block(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    recording = tmp_path / "recording.cast"
    recording.write_bytes(b'{"version": 2}\n')
    original_open = os.open

    def change_file_type(path, flags, *args, **kwargs):
        if os.fsdecode(path) == str(recording):
            assert flags & os.O_NONBLOCK
            recording.unlink()
            os.mkfifo(recording)
        return original_open(path, flags, *args, **kwargs)

    monkeypatch.setattr(os, "open", change_file_type)
    with pytest.raises(ValueError, match="regular file"):
        AsciinemaHandler([(1, "marker")], recording).merge_markers()
    assert recording.is_fifo()
    assert list(tmp_path.iterdir()) == [recording]


def test_write_failure_preserves_original_and_cleans_temp(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    recording = tmp_path / "recording.cast"
    original = b'{"version": 2}\n[1, "o", "event"]\n'
    recording.write_bytes(original)
    handler = AsciinemaHandler([(0.5, "marker")], recording)
    original_write_marker = handler._write_marker

    def fail_write(output_file, marker):
        original_write_marker(output_file, marker)
        raise ValueError("write failure")

    monkeypatch.setattr(handler, "_write_marker", fail_write)
    with pytest.raises(ValueError, match="write failure"):
        handler.merge_markers()
    assert recording.read_bytes() == original
    assert list(tmp_path.iterdir()) == [recording]


def test_nonfinite_marker_payload_preserves_original(tmp_path: Path) -> None:
    recording = tmp_path / "recording.cast"
    original = b'{"version": 2}\n[1, "o", "event"]\n'
    recording.write_bytes(original)

    with pytest.raises(ValueError):
        AsciinemaHandler([(0.5, math.nan)], recording).merge_markers()

    assert recording.read_bytes() == original
    assert list(tmp_path.iterdir()) == [recording]


def test_replace_failure_preserves_original_and_cleans_temp(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    recording = tmp_path / "recording.cast"
    original = b'{"version": 2}\n[1, "o", "event"]\n'
    recording.write_bytes(original)

    def fail_replace(source, target):
        assert source.parent == target.parent == tmp_path
        assert source != recording.with_suffix(".tmp")
        assert source.read_bytes() == (
            b'{"version": 2}\n[0.5, "m", "marker"]\n[1, "o", "event"]\n'
        )
        raise OSError("replace failure")

    monkeypatch.setattr(Path, "replace", fail_replace)
    with pytest.raises(OSError, match="replace failure"):
        AsciinemaHandler([(0.5, "marker")], recording).merge_markers()
    assert recording.read_bytes() == original
    assert list(tmp_path.iterdir()) == [recording]


def test_growth_aborts_merge_without_reading_past_initial_size(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    recording = tmp_path / "recording.cast"
    original = b'{"version": 2}\n[1, "o", "event"]\n'
    appended = b'[2, "o", "appended"]\n'
    recording.write_bytes(original)
    handler = AsciinemaHandler([(0.5, "marker")], recording)
    original_process = handler._process_recording_line
    processed = []

    def append_during_merge(line, output_file, marker_index):
        processed.append(line)
        if len(processed) == 1:
            with recording.open("ab") as stream:
                stream.write(appended)
        return original_process(line, output_file, marker_index)

    monkeypatch.setattr(handler, "_process_recording_line", append_during_merge)
    with pytest.raises(ValueError, match="Recording changed"):
        handler.merge_markers()
    assert processed == ['[1, "o", "event"]\n']
    assert recording.read_bytes() == original + appended
    assert list(tmp_path.iterdir()) == [recording]
