import json
import os
import subprocess
from collections.abc import Callable
from pathlib import Path
from typing import Any
from unittest.mock import Mock

import pytest

from harbor.metrics import uv_script
from harbor.metrics.uv_script import UvScript

LIMIT = 16 * 1024 * 1024


@pytest.fixture
def script(tmp_path: Path) -> Path:
    path = tmp_path / "metric.py"
    path.touch()
    return path


def fifo(path: Path) -> None:
    try:
        os.mkfifo(path)
    except (AttributeError, NotImplementedError, OSError) as error:
        pytest.skip(f"FIFO fixture is unavailable: {error}")


def fake_run(
    monkeypatch: pytest.MonkeyPatch,
    action: Callable[[Path], None] | None = None,
    returncode: int = 0,
    stderr: str = "",
) -> Mock:
    def run(command: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        output = Path(command[command.index("-o") + 1])
        if action is None:
            output.write_bytes(b"{}")
        else:
            action(output)
        return subprocess.CompletedProcess(command, returncode, "", stderr)

    mock = Mock(side_effect=run)
    monkeypatch.setattr(uv_script.subprocess, "run", mock)
    return mock


@pytest.mark.parametrize(
    "case",
    [
        "\x00",
        "\n",
        "\r",
        "\t",
        "\x1f",
        "\x7f",
        "\x85",
        "missing",
        "directory",
        "fifo",
        "device",
    ],
)
def test_rejects_bad_script_path(case: str, tmp_path: Path) -> None:
    path = tmp_path / f"metric{case}.py"
    if case == "directory":
        path.mkdir()
    elif case == "fifo":
        fifo(path)
    elif case == "device":
        path = Path("/dev/null")
        if not path.exists() or path.is_file():
            pytest.skip("A non-regular character device is unavailable")
    expected = FileNotFoundError if case == "missing" else ValueError
    with pytest.raises(expected):
        UvScript(str(path))


@pytest.mark.parametrize(
    "timeout", [True, False, 0, 0.0, -1, float("nan"), float("inf"), float("-inf")]
)
def test_rejects_invalid_timeout(script: Path, timeout: float) -> None:
    with pytest.raises(ValueError):
        UvScript(script, timeout=timeout)


@pytest.mark.parametrize(("timeout", "expected"), [(None, 300.0), (12.5, 12.5)])
def test_passes_timeout(script, monkeypatch, timeout, expected) -> None:
    run = fake_run(monkeypatch)
    kwargs = {} if timeout is None else {"timeout": timeout}
    assert UvScript(script, **kwargs).compute([]) == {}
    assert run.call_args.kwargs["timeout"] == expected


def test_writes_jsonl_with_none(script: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    records = []

    def action(output: Path) -> None:
        lines = output.with_name("rewards.jsonl").read_text(encoding="utf-8")
        records.extend(map(json.loads, lines.splitlines()))
        output.write_bytes(b"{}")

    fake_run(monkeypatch, action)
    rewards = [{"reward": 1}, None, {"nested": {"values": [2.5, "ok"]}}]
    assert UvScript(script).compute(rewards) == {}
    assert records == rewards


@pytest.mark.parametrize("value", [float("nan"), float("inf"), float("-inf")])
def test_non_finite_input_before_run(script, monkeypatch, value) -> None:
    run = fake_run(monkeypatch)
    with pytest.raises(ValueError):
        UvScript(script).compute([{"outer": [{"value": value}]}])
    run.assert_not_called()


def test_failed_run(script: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fake_run(monkeypatch, returncode=2, stderr="metric failed")
    with pytest.raises(RuntimeError, match="metric failed"):
        UvScript(script).compute([])


def test_timed_out_run(script: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    run = Mock(side_effect=subprocess.TimeoutExpired(["uv"], 1.0))
    monkeypatch.setattr(uv_script.subprocess, "run", run)
    with pytest.raises((TimeoutError, RuntimeError)) as error:
        UvScript(script, timeout=1.0).compute([])
    assert (
        "timed out" in str(error.value).lower() or "timeout" in str(error.value).lower()
    )


@pytest.mark.parametrize(
    "kind", ["missing", "directory", "fifo", "external-symlink", "internal-symlink"]
)
def test_rejects_bad_output_path(script, tmp_path, monkeypatch, kind) -> None:
    def action(output: Path) -> None:
        if kind == "directory":
            output.mkdir()
        elif kind == "fifo":
            fifo(output)
        elif kind != "missing":
            target = (
                output.parent if kind == "internal-symlink" else tmp_path
            ) / "target.json"
            target.write_bytes(b"{}")
            try:
                output.symlink_to(target)
            except OSError as error:
                pytest.skip(f"Symlink fixture is unavailable: {error}")

    fake_run(monkeypatch, action)
    expected = FileNotFoundError if kind == "missing" else ValueError
    with pytest.raises(expected):
        UvScript(script).compute([])


@pytest.mark.parametrize(
    "payload",
    [
        b'{"score":',
        b"[]",
        b'"score"',
        b"1",
        b"1.5",
        b"true",
        b"null",
        b'{"score":true}',
        b'{"score":null}',
        b'{"score":"1"}',
        b'{"score":[1]}',
        b'{"score":{"nested":1}}',
        b'{"score":NaN}',
        b'{"score":Infinity}',
        b'{"score":-Infinity}',
        b'{"score":1e400}',
    ],
)
def test_rejects_bad_output(script, monkeypatch, payload) -> None:
    fake_run(monkeypatch, lambda output: output.write_bytes(payload))
    with pytest.raises(ValueError):
        UvScript(script).compute([])


@pytest.mark.parametrize(
    ("payload", "expected"),
    [
        (
            b'{"integer":2,"float":-0.5,"zero":0,"exponent":1e3}',
            {"integer": 2, "float": -0.5, "zero": 0, "exponent": 1000.0},
        ),
        (b"{}", {}),
    ],
)
def test_accepts_valid_output(script, monkeypatch, payload, expected) -> None:
    fake_run(monkeypatch, lambda output: output.write_bytes(payload))
    assert UvScript(script).compute([]) == expected


@pytest.mark.parametrize("size", [LIMIT, LIMIT + 1])
def test_output_byte_limit(script, monkeypatch, size) -> None:
    def write_padded_object(output: Path) -> None:
        with output.open("wb") as stream:
            stream.write(b"{}")
            stream.write(b" " * (size - 2))

    fake_run(monkeypatch, write_padded_object)
    metric = UvScript(script)
    if size == LIMIT:
        assert metric.compute([]) == {}
    else:
        with pytest.raises(ValueError, match="size limit"):
            metric.compute([])
