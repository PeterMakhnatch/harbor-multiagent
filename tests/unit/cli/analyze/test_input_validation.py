import os
import signal
import stat
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
import typer
from typer.testing import CliRunner

from harbor.cli.analyze import analyze_command, check_command

pytestmark = pytest.mark.unit

app = typer.Typer()
app.command(name="check")(check_command)
app.command(name="analyze")(analyze_command)
runner = CliRunner()
MAX_FILE_BYTES = 4 * 1024 * 1024

INVALID_IDENTIFIERS = [
    "",
    " ",
    "\t",
    " leading",
    "trailing ",
    "two words",
    "two\twords",
    "two\u00a0words",
    "line\nbreak",
    "control\x1fchar",
    "delete\x7fchar",
    "zero\u200bwidth",
    "nul\x00char",
]


@pytest.fixture(params=["check", "analyze"])
def command(request):
    return request.param


@pytest.fixture
def backend(command, tmp_path):
    report = SimpleNamespace(
        results=[
            SimpleNamespace(
                task_name="task",
                trial_name="trial",
                checks={},
                summary=None,
                cost_usd=None,
                error=None,
            )
        ]
    )
    target = (
        "harbor.analyze.checker.run_checks"
        if command == "check"
        else "harbor.analyze.analyzer.run_analyze"
    )
    with patch(target, new_callable=AsyncMock, return_value=(report, tmp_path)) as mock:
        yield mock


def _assert_rejected(result, backend, option):
    assert result.exit_code == 1, result.output
    assert isinstance(result.exception, SystemExit), result.exception
    backend.assert_not_called()
    assert option in result.output


def _limit_option(command):
    return "--n-tasks" if command == "check" else "--n-trials"


@pytest.mark.parametrize("option", ["--rubric", "--prompt"])
@pytest.mark.parametrize("kind", ["missing", "directory", "device", "oversized"])
def test_rejects_invalid_file(command, backend, tmp_path, monkeypatch, option, kind):
    monkeypatch.chdir(tmp_path)
    path = Path("[red]file")
    if kind == "directory":
        path.mkdir()
    elif kind == "device":
        path = Path(os.devnull)
        if not path.exists() or not stat.S_ISCHR(path.stat().st_mode):
            pytest.skip("no character device available")
    elif kind == "oversized":
        with path.open("wb") as file:
            file.truncate(MAX_FILE_BYTES + 1)

    result = runner.invoke(app, [command, ".", option, str(path)])

    _assert_rejected(result, backend, option)
    if kind == "missing":
        assert str(path) in result.output


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="requires POSIX FIFO")
@pytest.mark.parametrize("option", ["--rubric", "--prompt"])
def test_rejects_fifo_without_blocking(command, backend, tmp_path, option):
    path = tmp_path / "fifo"
    os.mkfifo(path)

    def blocked(signum, frame):
        raise AssertionError("CLI blocked on FIFO")

    previous_handler = signal.signal(signal.SIGALRM, blocked)
    previous_alarm = signal.alarm(5)
    try:
        result = runner.invoke(app, [command, str(tmp_path), option, str(path)])
    finally:
        signal.alarm(0)
        signal.signal(signal.SIGALRM, previous_handler)
        signal.alarm(previous_alarm)

    _assert_rejected(result, backend, option)


@pytest.mark.parametrize("option", ["--rubric", "--prompt"])
def test_rejects_unreadable_file(command, backend, tmp_path, monkeypatch, option):
    path = tmp_path / "unreadable"
    path.write_text("contents")
    path.chmod(0)
    try:
        if os.access(path, os.R_OK):
            real_access = os.access

            def deny_file(name, mode, *args, **kwargs):
                if name in (path, str(path)) and mode & os.R_OK:
                    return False
                return real_access(name, mode, *args, **kwargs)

            monkeypatch.setattr(os, "access", deny_file)

        result = runner.invoke(app, [command, str(tmp_path), option, str(path)])
    finally:
        path.chmod(0o600)

    _assert_rejected(result, backend, option)


@pytest.mark.parametrize("size", [1, MAX_FILE_BYTES])
def test_accepts_readable_files(command, backend, tmp_path, size):
    rubric = tmp_path / "rubric.toml"
    prompt = tmp_path / "prompt.txt"
    for path in (rubric, prompt):
        with path.open("wb") as file:
            file.truncate(size)

    result = runner.invoke(
        app, [command, str(tmp_path), "--rubric", str(rubric), "--prompt", str(prompt)]
    )

    assert result.exit_code == 0, result.output
    backend.assert_awaited_once()
    kwargs = backend.call_args.kwargs
    assert kwargs["rubric_path"] == rubric
    assert kwargs["prompt_path"] == prompt


def test_missing_positional_path_renders_literal_markers(
    command, tmp_path, monkeypatch
):
    monkeypatch.chdir(tmp_path)
    path = "[red]missing"

    result = runner.invoke(app, [command, path])

    assert result.exit_code == 1, result.output
    assert isinstance(result.exception, SystemExit), result.exception
    assert path in result.output
    assert "does not exist" in result.output


@pytest.mark.parametrize("option", ["--agent", "--model"])
@pytest.mark.parametrize("value", INVALID_IDENTIFIERS)
def test_rejects_invalid_identifier(command, backend, tmp_path, option, value):
    result = runner.invoke(app, [command, str(tmp_path), option, value])

    _assert_rejected(result, backend, option)


@pytest.mark.parametrize("key", INVALID_IDENTIFIERS)
def test_rejects_invalid_env_key_without_leaking_value(command, backend, tmp_path, key):
    secret = "sensitive-env-value"
    item = f"{key}={secret}"

    result = runner.invoke(app, [command, str(tmp_path), "--agent-env", item])

    _assert_rejected(result, backend, "--agent-env")
    assert item not in result.output
    assert secret not in result.output


def test_rejects_env_missing_equals_without_leaking_token(command, backend, tmp_path):
    token = "sensitive-env-token"

    result = runner.invoke(app, [command, str(tmp_path), "--agent-env", token])

    _assert_rejected(result, backend, "--agent-env")
    assert token not in result.output


def test_rejects_nul_in_env_value_without_leaking_value(command, backend, tmp_path):
    result = runner.invoke(
        app,
        [
            command,
            str(tmp_path),
            "--agent-env",
            "TOKEN=sensitive-left\x00sensitive-right",
        ],
    )

    _assert_rejected(result, backend, "--agent-env")
    assert "sensitive-left" not in result.output
    assert "sensitive-right" not in result.output


def test_preserves_env_parsing(command, backend, tmp_path):
    args = [command, str(tmp_path), "--agent", "claude-code", "--model", "org/model"]
    for item in (
        "EMPTY=",
        "EQUALS=a=b=c",
        "SPACES=  some text  ",
        "NUMERIC=123",
        "BOOLEAN=true",
        'JSON={"key": true}',
        "DUPLICATE=first",
        "DUPLICATE=second",
    ):
        args.extend(["--agent-env", item])

    result = runner.invoke(app, args)

    assert result.exit_code == 0, result.output
    backend.assert_awaited_once()
    kwargs = backend.call_args.kwargs
    assert kwargs["agent"] == "claude-code"
    assert kwargs["model"] == "org/model"
    assert kwargs["agent_env"] == {
        "EMPTY": "",
        "EQUALS": "a=b=c",
        "SPACES": "some text",
        "NUMERIC": "123",
        "BOOLEAN": "true",
        "JSON": '{"key": true}',
        "DUPLICATE": "second",
    }


@pytest.mark.parametrize("option", ["--n-concurrent", "--n-attempts", "limit"])
@pytest.mark.parametrize("position", ["negative", "zero", "above_maximum"])
def test_rejects_out_of_range_counts(command, backend, tmp_path, option, position):
    maximum = 100_000 if option == "limit" else 1024
    if option == "limit":
        option = _limit_option(command)
    count = {"negative": -1, "zero": 0, "above_maximum": maximum + 1}[position]

    result = runner.invoke(app, [command, str(tmp_path), option, str(count)])

    _assert_rejected(result, backend, option)


@pytest.mark.parametrize("count,limit", [(1, 1), (1024, 100_000)])
def test_accepts_count_boundaries(command, backend, tmp_path, count, limit):
    result = runner.invoke(
        app,
        [
            command,
            str(tmp_path),
            "--n-concurrent",
            str(count),
            "--n-attempts",
            str(count),
            _limit_option(command),
            str(limit),
        ],
    )

    assert result.exit_code == 0, result.output
    backend.assert_awaited_once()
    kwargs = backend.call_args.kwargs
    assert kwargs["n_concurrent"] == count
    assert kwargs["n_attempts"] == count
    assert kwargs[_limit_option(command).removeprefix("--").replace("-", "_")] == limit
