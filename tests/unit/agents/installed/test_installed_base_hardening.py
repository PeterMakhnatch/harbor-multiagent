import json
import os
import shlex
import signal
import stat
import tempfile
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from harbor.agents.installed import base
from harbor.agents.installed.base import (
    AgentAuthenticationError,
    ApiRateLimitError,
    ErrorPattern,
    NonZeroAgentExitCodeError,
)
from harbor.agents.installed.claude_code import ClaudeCode
from harbor.environments.base import ExecResult

SESSION_ID = "d7d4e19e-608d-44ef-b166-cd050ef274ba"


def _environment(default_user=None):
    env = AsyncMock()
    env.default_user = default_user
    env.exec.return_value = ExecResult(return_code=0)
    return env


@pytest.fixture(params=["", ".", "..", "a/b", "a\\b", "a\0b", "../escape", "/escape"])
def unsafe_filename(request, tmp_path, monkeypatch):
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    if request.param.startswith("/"):
        return str(tmp_path / request.param[1:])
    return request.param


@pytest.fixture
def permissive_umask():
    previous = os.umask(0)
    try:
        yield
    finally:
        os.umask(previous)


@pytest.fixture
def atif_file(tmp_path):
    path = tmp_path / "trajectory.json"
    path.write_text(
        json.dumps(
            {
                "session_id": SESSION_ID,
                "agent": {"name": "claude-code", "version": "1"},
                "steps": [{"step_id": 1, "source": "user", "message": "café"}],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    return path


@pytest.mark.asyncio
async def test_config_rejects_unsafe_filename(temp_dir, unsafe_filename):
    agent = ClaudeCode(logs_dir=temp_dir)
    env = _environment("agent")

    with pytest.raises(ValueError, match="(?i)filename"):
        await agent._upload_config_text(
            env,
            content="secret",
            remote_path="/tmp/config.json",
            filename=unsafe_filename,
        )
    env.upload_file.assert_not_awaited()
    env.exec.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("default_user", [None, "agent"])
@pytest.mark.usefixtures("permissive_umask")
async def test_config_stages_private_utf8_and_protects_named_user_upload(
    temp_dir, default_user
):
    agent = ClaudeCode(logs_dir=temp_dir)
    env = _environment(default_user)
    remote_path = "/tmp/agent config.json"
    content = "clé=秘密\n"

    def capture(source: Path, target: str):
        assert source.name == "config.json"
        assert stat.S_IMODE(source.stat().st_mode) == 0o600
        assert source.read_bytes() == content.encode("utf-8")
        assert target == remote_path

    env.upload_file.side_effect = capture
    await agent._upload_config_text(
        env, content=content, remote_path=remote_path, filename="config.json"
    )
    env.upload_file.assert_awaited_once()
    if default_user is not None:
        env.exec.assert_awaited_once()
        kwargs = env.exec.await_args.kwargs
        assert kwargs["user"] == "root"
        quoted_path = shlex.quote(remote_path)
        assert kwargs["command"].endswith(
            f"chown agent {quoted_path} && chmod 600 {quoted_path}"
        )


@pytest.mark.asyncio
async def test_converted_atif_rejects_unsafe_filename(
    temp_dir, atif_file, unsafe_filename, monkeypatch
):
    agent = ClaudeCode(logs_dir=temp_dir, load_trajectory=atif_file)
    env = _environment()
    monkeypatch.setattr(
        agent, "atif_to_native_trajectory", lambda *_: (unsafe_filename, "session")
    )

    with pytest.raises(ValueError, match="(?i)filename"):
        await agent._seed_load_trajectory(env)
    env.upload_file.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.usefixtures("permissive_umask")
async def test_converted_atif_stages_private_file(temp_dir, atif_file):
    agent = ClaudeCode(logs_dir=temp_dir, load_trajectory=atif_file)
    env = _environment()

    def capture(source: Path, target: str):
        assert stat.S_IMODE(source.stat().st_mode) == 0o600
        assert source.name == f"{SESSION_ID}.jsonl"
        assert target == f"/logs/agent/sessions/projects/-app/{SESSION_ID}.jsonl"
        event = json.loads(source.read_text(encoding="utf-8"))
        assert event["message"]["content"] == "café"
        assert event["sessionId"] == SESSION_ID

    env.upload_file.side_effect = capture
    assert await agent._seed_load_trajectory(env) == SESSION_ID
    env.upload_file.assert_awaited_once()


def test_atif_byte_limit_accepts_exact_boundary_and_rejects_one_more(
    temp_dir, atif_file, monkeypatch
):
    data = atif_file.read_bytes()
    monkeypatch.setattr(base, "MAX_LOAD_TRAJECTORY_BYTES", len(data))
    agent = ClaudeCode(logs_dir=temp_dir, load_trajectory=atif_file)
    assert agent._atif_load_trajectory.steps[0].message == "café"

    atif_file.write_bytes(data + b" ")
    with pytest.raises(ValueError, match="not a valid ATIF trajectory"):
        ClaudeCode(logs_dir=temp_dir, load_trajectory=atif_file)


@pytest.mark.parametrize(
    "invalid", [b"\xff", b'"'], ids=["invalid-utf8", "invalid-json"]
)
def test_atif_rejects_invalid_utf8_or_json(temp_dir, atif_file, invalid):
    atif_file.write_bytes(atif_file.read_bytes().replace(b"\xc3\xa9", invalid))
    with pytest.raises(ValueError, match="not a valid ATIF trajectory"):
        ClaudeCode(logs_dir=temp_dir, load_trajectory=atif_file)


def test_atif_dangling_symlink_reports_missing(temp_dir, tmp_path):
    path = tmp_path / "trajectory.json"
    path.symlink_to(tmp_path / "missing.json")
    with pytest.raises(ValueError, match="load_trajectory file not found"):
        ClaudeCode(logs_dir=temp_dir, load_trajectory=path)


def test_atif_rejects_directory(temp_dir, tmp_path):
    path = tmp_path / "trajectory.json"
    path.mkdir()
    with pytest.raises(ValueError, match="regular"):
        ClaudeCode(logs_dir=temp_dir, load_trajectory=path)


@pytest.mark.skipif(
    not hasattr(os, "mkfifo") or not hasattr(signal, "SIGALRM"),
    reason="Requires POSIX FIFOs and alarms",
)
def test_atif_rejects_fifo_without_blocking(temp_dir, tmp_path):
    path = tmp_path / "trajectory.json"
    os.mkfifo(path)

    def blocked(*_):
        raise AssertionError("ATIF validation blocked on FIFO")

    handler = signal.signal(signal.SIGALRM, blocked)
    signal.alarm(2)
    try:
        with pytest.raises(ValueError, match="regular"):
            ClaudeCode(logs_dir=temp_dir, load_trajectory=path)
    finally:
        signal.alarm(0)
        signal.signal(signal.SIGALRM, handler)


class _BoundedClassifier(ClaudeCode):
    ERROR_PATTERNS = [
        ErrorPattern(r"rate limit", ApiRateLimitError),
        ErrorPattern(r"Not logged in", AgentAuthenticationError),
    ]


@pytest.mark.parametrize("long_stream", ["stdout", "stderr"])
@pytest.mark.parametrize(
    "head,middle,tail,expected",
    [
        ("rate limit", "", "", ApiRateLimitError),
        ("", "", "Not logged in", AgentAuthenticationError),
        ("", "rate limit", "", NonZeroAgentExitCodeError),
        ("rate limit", "", "Not logged in", AgentAuthenticationError),
    ],
)
def test_classifier_keeps_head_and_tail_but_omits_middle(
    temp_dir, long_stream, head, middle, tail, expected
):
    agent = _BoundedClassifier(logs_dir=temp_dir)
    pad = "x" * base.MAX_ERROR_CLASSIFICATION_CHARS
    result = ExecResult(
        return_code=1, **{long_stream: head + pad + middle + pad + tail}
    )
    assert type(agent._classify_exec_error("agent", result)) is expected


@pytest.mark.parametrize(
    "extra,expected", [(0, ApiRateLimitError), (1, NonZeroAgentExitCodeError)]
)
def test_classifier_truncates_only_above_limit(temp_dir, extra, expected):
    agent = _BoundedClassifier(logs_dir=temp_dir)
    limit = base.MAX_ERROR_CLASSIFICATION_CHARS
    stdout = ("x" * (limit // 4) + "rate limit").ljust(limit - 1 + extra, "x")
    result = ExecResult(return_code=1, stdout=stdout)
    assert type(agent._classify_exec_error("agent", result)) is expected


def test_classifier_does_not_join_disconnected_error_fragments(temp_dir):
    agent = _BoundedClassifier(logs_dir=temp_dir)
    limit = base.MAX_ERROR_CLASSIFICATION_CHARS
    head = "rate ".rjust(limit // 4, "x")
    tail = "limit".ljust(limit - limit // 4 - 1, "x")
    result = ExecResult(return_code=1, stdout=head + "x" * limit + tail)
    assert (
        type(agent._classify_exec_error("agent", result)) is NonZeroAgentExitCodeError
    )
