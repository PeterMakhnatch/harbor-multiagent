import logging
import os
import stat
import time
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from harbor.agents.installed.base import AgentAuthenticationError, ApiRateLimitError
from harbor.agents.installed.claude_code import ClaudeCode
from harbor.agents.installed.codex import Codex
from harbor.agents.installed.mini_swe_agent import MiniSweAgent
from harbor.agents.mcp_headers import MCPHeaderEnv
from harbor.bridges.acp import ACPBridge
from harbor.constants import MAIN_SERVICE_NAME
from harbor.llms.base import ContextLengthExceededError
from harbor.models.bridge import BridgeConfig, BridgeKind
from harbor.models.task.config import MCPServerConfig
from harbor.models.task.verifier_mode import VerifierEnvironmentMode
from harbor.models.trial.config import AgentConfig, TaskConfig, TrialConfig
from harbor.models.trial.error_policy import ErrorPolicyOverride
from harbor.models.trial.paths import EnvironmentPaths
from harbor.trial import trial as trial_module
from harbor.trial.errors import (
    AgentTimeoutError,
    EnvironmentStartTimeoutError,
    VerifierTimeoutError,
)
from harbor.trial.hooks import TrialEvent
from harbor.trial.single_step import SingleStepTrial

_NO_MCP_HEADERS = MCPHeaderEnv(refs={}, env={}, secrets=frozenset())


def _single_step_trial(tmp_path: Path) -> SingleStepTrial:
    trial = object.__new__(SingleStepTrial)
    trial.logger = MagicMock()
    trial._log_handler = None
    trial._are_artifacts_collected = False
    trial._verifier_timeout_sec = 600.0
    trial._artifact_handler = SimpleNamespace(
        download_artifacts=AsyncMock(),
        sidecar_services=lambda artifacts=None: set(),
        begin_collection=MagicMock(),
    )
    trial.task = SimpleNamespace(
        config=SimpleNamespace(verifier=SimpleNamespace(collect=[]))
    )
    trial.agent_environment = object()
    trial.agent_env_paths = EnvironmentPaths()
    trial.paths = SimpleNamespace(artifacts_dir=tmp_path / "artifacts")
    trial._result = object()
    trial._sync_agent_output = AsyncMock()
    trial._stop_agent_environment = AsyncMock()
    trial.bridge = None
    trial._bridge_setup_started = False
    trial._bridge_ready = False
    trial._bridge_closed = False
    trial._bridge_cleanup_task = None
    return trial


@pytest.mark.asyncio
async def test_collect_artifacts_is_idempotent(tmp_path: Path) -> None:
    trial = _single_step_trial(tmp_path)

    await trial._collect_artifacts()
    await trial._collect_artifacts()

    trial._artifact_handler.download_artifacts.assert_awaited_once_with(
        trial.agent_environment,
        tmp_path / "artifacts",
        source_artifacts_dir=EnvironmentPaths().artifacts_dir,
        artifacts=None,
        services={MAIN_SERVICE_NAME},
    )


@pytest.mark.asyncio
async def test_recover_outputs_skips_artifact_collection_when_already_collected(
    tmp_path: Path,
) -> None:
    trial = _single_step_trial(tmp_path)
    await trial._collect_artifacts()

    await trial._recover_outputs()

    trial._artifact_handler.download_artifacts.assert_awaited_once()
    trial._stop_agent_environment.assert_awaited_once()


@pytest.mark.asyncio
async def test_recover_outputs_collects_artifacts_when_not_collected(
    tmp_path: Path,
) -> None:
    trial = _single_step_trial(tmp_path)

    await trial._recover_outputs()

    trial._artifact_handler.download_artifacts.assert_awaited_once()
    trial._stop_agent_environment.assert_awaited_once()


@pytest.mark.asyncio
async def test_collect_artifacts_runs_sidecar_pass_after_main(tmp_path: Path) -> None:
    """Sidecar artifacts are collected in a second pass after main's."""
    trial = _single_step_trial(tmp_path)
    trial._artifact_handler = SimpleNamespace(
        download_artifacts=AsyncMock(),
        sidecar_services=lambda artifacts=None: {"db"},
        begin_collection=MagicMock(),
    )
    trial.agent_environment = SimpleNamespace(
        service_exec=AsyncMock(),
        stop_service=AsyncMock(),
    )

    await trial._collect_artifacts()

    calls = trial._artifact_handler.download_artifacts.await_args_list
    assert len(calls) == 2
    assert calls[0].kwargs["services"] == {MAIN_SERVICE_NAME}
    assert calls[1].kwargs["services"] == {"db"}
    # Without stop_main_before_sidecars the main service must not be stopped.
    trial.agent_environment.stop_service.assert_not_awaited()


@pytest.mark.asyncio
async def test_collect_artifacts_stops_main_before_sidecar_pass(
    tmp_path: Path,
) -> None:
    """In separate mode, main is stopped before sidecar evidence is pulled."""
    trial = _single_step_trial(tmp_path)
    events: list[str] = []

    async def download_artifacts(*args, **kwargs):
        services = kwargs["services"]
        events.append(f"download:{','.join(sorted(services))}")

    async def stop_service(service):
        events.append(f"stop:{service}")

    trial._artifact_handler = SimpleNamespace(
        download_artifacts=AsyncMock(side_effect=download_artifacts),
        sidecar_services=lambda artifacts=None: {"db"},
        begin_collection=MagicMock(),
    )
    trial.agent_environment = SimpleNamespace(
        service_exec=AsyncMock(),
        stop_service=AsyncMock(side_effect=stop_service),
    )

    await trial._collect_artifacts(stop_main_before_sidecars=True)

    assert events == [
        f"download:{MAIN_SERVICE_NAME}",
        f"stop:{MAIN_SERVICE_NAME}",
        "download:db",
    ]


@pytest.mark.asyncio
async def test_install_only_runs_prepare_but_skips_run(tmp_path: Path) -> None:
    trial = _single_step_trial(tmp_path)
    trial.config = SimpleNamespace(install_only=True, trial_name="t")
    trial._result = object()
    trial._init_result = MagicMock()
    trial._emit = AsyncMock()
    trial._prepare = AsyncMock()
    trial._run = AsyncMock()
    trial._finalize = AsyncMock()
    trial._close_logger_handler = MagicMock()
    trial._scrub_jobs_dir = MagicMock()

    await trial.run()

    trial._prepare.assert_awaited_once()
    trial._run.assert_not_awaited()
    trial._finalize.assert_awaited_once()


@pytest.mark.asyncio
async def test_run_invokes_run_when_not_install_only(tmp_path: Path) -> None:
    trial = _single_step_trial(tmp_path)
    trial.config = SimpleNamespace(install_only=False, trial_name="t")
    trial._result = object()
    trial._init_result = MagicMock()
    trial._emit = AsyncMock()
    trial._prepare = AsyncMock()
    trial._run = AsyncMock()
    trial._finalize = AsyncMock()
    trial._close_logger_handler = MagicMock()
    trial._scrub_jobs_dir = MagicMock()

    await trial.run()

    trial._prepare.assert_awaited_once()
    trial._run.assert_awaited_once()


@pytest.mark.asyncio
async def test_run_records_keyboard_interrupt_as_cancelled(tmp_path: Path) -> None:
    trial = _single_step_trial(tmp_path)
    trial.config = SimpleNamespace(
        install_only=False, trial_name="t", override_error_policy=None
    )
    trial._result = SimpleNamespace(exception_info=None)
    trial.paths = SimpleNamespace(exception_message_path=tmp_path / "exception.txt")
    trial._init_result = MagicMock()
    trial._emit = AsyncMock()
    trial._prepare = AsyncMock()
    trial._run = AsyncMock(side_effect=KeyboardInterrupt)
    trial._recover_outputs = AsyncMock()
    trial._finalize = AsyncMock()
    trial._close_logger_handler = MagicMock()
    trial._scrub_jobs_dir = MagicMock()

    with pytest.raises(KeyboardInterrupt):
        await trial.run()

    assert trial.result.exception_info.exception_type == "CancelledError"


@pytest.mark.asyncio
@pytest.mark.parametrize("raise_error", [False, True])
async def test_run_scrubs_persisted_output_on_success_and_error(
    tmp_path: Path, raise_error: bool
) -> None:
    secrets = {
        "agent-secret-value",
        "task-secret-value",
        "override-secret",
        "user-agent-secret",
        "acp-secret-value",
    }
    trial = _single_step_trial(tmp_path)
    trial.config = SimpleNamespace(
        install_only=False,
        trial_name="t",
        agent=AgentConfig(),
        user_agent=AgentConfig(),
        verifier=SimpleNamespace(env={"OVERRIDE_API_KEY": "override-secret"}),
    )
    trial.agent = SimpleNamespace(
        extra_env={"AGENT_API_KEY": "agent-secret-value"},
        mcp_header_env=_NO_MCP_HEADERS,
    )
    trial.bridge = SimpleNamespace(
        env=lambda: {"ANTHROPIC_API_KEY": "acp-secret-value"}
    )
    trial.user_agent = SimpleNamespace(
        extra_env={"USER_AGENT_API_KEY": "user-agent-secret"},
        mcp_header_env=_NO_MCP_HEADERS,
    )
    trial.task.config.verifier.env = {"TASK_API_KEY": "task-secret-value"}
    trial.paths = SimpleNamespace(trial_dir=tmp_path)
    trial._init_result = MagicMock()
    trial._emit = AsyncMock()
    trial._prepare = AsyncMock()

    async def leaky_run() -> None:
        path = tmp_path / "agent" / "credentials.json"
        path.parent.mkdir()
        path.write_text("\n".join(secrets))
        (tmp_path / "artifact.bin").write_bytes(b"\0agent-secret-value")
        (tmp_path / "invalid.bin").write_bytes(b"\xffagent-secret-value")
        if raise_error:
            raise RuntimeError("task-secret-value")

    trial._run = AsyncMock(side_effect=leaky_run)
    trial._record_exception = MagicMock(
        side_effect=lambda exc: (tmp_path / "exception.txt").write_text(str(exc))
    )
    trial._recover_outputs = AsyncMock()
    trial._finalize = AsyncMock(
        side_effect=lambda: (tmp_path / "result.json").write_text("override-secret")
    )
    trial._close_logger_handler = MagicMock()

    await trial.run()

    assert all(
        secret not in path.read_text()
        for secret in secrets
        for path in tmp_path.rglob("*")
        if path.is_file() and path.suffix != ".bin"
    )
    assert (tmp_path / "artifact.bin").read_bytes() == b"\0agent-secret-value"
    assert (tmp_path / "invalid.bin").read_bytes() == b"\xffagent-secret-value"


def test_scrub_skips_bridge_env_without_user_agent(tmp_path: Path) -> None:
    trial = _single_step_trial(tmp_path)
    trial.config = SimpleNamespace(
        agent=AgentConfig(), user_agent=None, verifier=SimpleNamespace(env={})
    )
    trial.agent = SimpleNamespace(
        extra_env={"AGENT_API_KEY": "agent-secret-value"},
        mcp_header_env=_NO_MCP_HEADERS,
    )
    trial.bridge = SimpleNamespace(
        env=MagicMock(side_effect=AssertionError("bridge env must not be called"))
    )
    trial.user_agent = None
    trial.task.config.verifier.env = {}
    trial.paths = SimpleNamespace(trial_dir=tmp_path)
    (tmp_path / "output.txt").write_text("agent-secret-value")

    trial._scrub_jobs_dir()

    trial.bridge.env.assert_not_called()
    assert (tmp_path / "output.txt").read_text() == "[REDACTED]"


@pytest.mark.parametrize("role", ["agent", "user_agent"])
@pytest.mark.parametrize(
    "scoped_value,host_value,expected",
    [
        ("scoped-value", "ambient-value", "[REDACTED]|ambient-value"),
        (None, "ambient-value", "scoped-value|[REDACTED]"),
        ("${SELECTED}", "ambient-value", "scoped-value|[REDACTED]"),
        ("", "ambient-value", "scoped-value|ambient-value"),
        (None, None, "scoped-value|ambient-value"),
        ("${MISSING_SELECTED}", "ambient-value", "scoped-value|ambient-value"),
    ],
    ids=["scoped", "ambient", "template", "empty", "missing", "unresolved"],
)
def test_scrub_explicitly_selected_credentials(
    tmp_path: Path, monkeypatch, role, scoped_value, host_value, expected
) -> None:
    monkeypatch.delenv("MISSING_SELECTED", raising=False)
    if host_value is None:
        monkeypatch.delenv("SELECTED", raising=False)
    else:
        monkeypatch.setenv("SELECTED", host_value)
    config = AgentConfig(
        model_api_key_name="SELECTED",
        env={} if scoped_value is None else {"SELECTED": scoped_value},
    )
    trial = _single_step_trial(tmp_path)
    trial.config = SimpleNamespace(
        agent=config if role == "agent" else AgentConfig(),
        user_agent=config if role == "user_agent" else None,
        verifier=SimpleNamespace(env={}),
    )
    trial.agent = SimpleNamespace(
        extra_env=trial.config.agent.env, mcp_header_env=_NO_MCP_HEADERS
    )
    trial.user_agent = (
        SimpleNamespace(extra_env=config.env, mcp_header_env=_NO_MCP_HEADERS)
        if role == "user_agent"
        else None
    )
    trial.task.config.verifier.env = {"OTHER_API_KEY": "other-secret"}
    trial.paths = SimpleNamespace(trial_dir=tmp_path)
    output = tmp_path / "output.txt"
    output.write_text("scoped-value|ambient-value|other-secret")

    trial._scrub_jobs_dir()

    assert output.read_text() == f"{expected}|[REDACTED]"


def _verifier_trial() -> SingleStepTrial:
    trial = object.__new__(SingleStepTrial)
    trial.config = TrialConfig(task=TaskConfig(path=Path(".")))
    trial.task = SimpleNamespace(
        config=SimpleNamespace(verifier=SimpleNamespace(user=None))
    )
    trial._result = SimpleNamespace(
        verifier=None, verifier_result=None, exception_info=None
    )
    trial.paths = SimpleNamespace(artifacts_dir=Path("."))
    trial._emit = AsyncMock()
    trial._run_separate_verifier = AsyncMock()
    trial._run_shared_verifier = AsyncMock()
    trial._verifier_timeout_sec = 45.0
    trial._now = MagicMock(return_value=datetime.now(UTC))
    return trial


@pytest.mark.parametrize("mode", list(VerifierEnvironmentMode))
@pytest.mark.parametrize("override_grade", [None, False, True])
@pytest.mark.parametrize(
    ("error", "grade"),
    [
        (ContextLengthExceededError("budget exhausted"), True),
        (ApiRateLimitError("rate limited"), True),
        (RuntimeError("unknown failure"), True),
        (AgentAuthenticationError("bad credentials"), False),
    ],
)
async def test_agent_error_policy_controls_grading_without_skipping_collection(
    tmp_path: Path,
    mode: VerifierEnvironmentMode,
    error: Exception,
    grade: bool,
    override_grade: bool | None,
) -> None:
    trial = _verifier_trial()
    if override_grade is not None:
        trial.config.override_error_policy = {
            type(error).__name__: ErrorPolicyOverride(should_grade=override_grade)
        }
        grade = override_grade
    trial.logger = MagicMock()
    trial.task.config.agent = SimpleNamespace(user=None)
    trial.task.instruction = "test instruction"
    trial._agent_timeout_sec = 10
    trial._load_trajectory = None
    trial.paths.exception_message_path = tmp_path / "exception.txt"
    trial._run_agent_phase = AsyncMock(side_effect=error)
    trial._sync_agent_output = AsyncMock()
    trial._upload_agent_logs = AsyncMock()
    trial._collect_artifacts = AsyncMock()
    trial._stop_agent_environment = AsyncMock()

    with patch(
        "harbor.trial.single_step.resolve_task_verifier_mode", return_value=mode
    ):
        await trial._run()

    assert trial.result.exception_info.exception_type == type(error).__name__
    assert (trial.result.verifier is not None) is grade
    verifier = (
        trial._run_shared_verifier
        if mode == VerifierEnvironmentMode.SHARED
        else trial._run_separate_verifier
    )
    assert verifier.await_count == int(grade)
    trial._sync_agent_output.assert_awaited_once()
    trial._collect_artifacts.assert_awaited_once()
    trial._stop_agent_environment.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", list(VerifierEnvironmentMode))
@pytest.mark.parametrize(
    "error",
    [
        EnvironmentStartTimeoutError(
            "Verifier environment start timed out after 3600.0 seconds"
        ),
        VerifierTimeoutError("Verifier execution timed out after 45.0 seconds"),
        TimeoutError("Artifact upload timed out"),
    ],
)
async def test_verifier_errors_propagate_unchanged(
    mode: VerifierEnvironmentMode, error: Exception
) -> None:
    trial = _verifier_trial()
    trial._run_separate_verifier.side_effect = error
    trial._run_shared_verifier.side_effect = error

    with (
        patch(
            "harbor.trial.single_step.resolve_task_verifier_mode",
            return_value=mode,
        ),
        pytest.raises(type(error)) as exc_info,
    ):
        await trial._run_verifier()

    assert exc_info.value is error
    assert trial.result.verifier.finished_at is not None


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", list(VerifierEnvironmentMode))
async def test_verifier_error_replaces_graded_agent_error(
    tmp_path: Path, mode: VerifierEnvironmentMode
) -> None:
    trial = _verifier_trial()
    trial.logger = MagicMock()
    trial.task.config.agent = SimpleNamespace(user=None)
    trial.task.instruction = "test instruction"
    trial._agent_timeout_sec = 10
    trial._load_trajectory = None
    trial.paths.exception_message_path = tmp_path / "exception.txt"
    trial._run_agent_phase = AsyncMock(
        side_effect=AgentTimeoutError("Agent execution timed out after 10 seconds")
    )
    trial._sync_agent_output = AsyncMock()
    trial._upload_agent_logs = AsyncMock()
    trial._collect_artifacts = AsyncMock()
    trial._stop_agent_environment = AsyncMock()
    error = VerifierTimeoutError("Verifier execution timed out after 45.0 seconds")
    trial._run_separate_verifier.side_effect = error
    trial._run_shared_verifier.side_effect = error

    with patch(
        "harbor.trial.single_step.resolve_task_verifier_mode", return_value=mode
    ):
        try:
            await trial._run()
        except VerifierTimeoutError as exc:
            trial._record_exception(exc)

    assert trial.result.exception_info.exception_type == "VerifierTimeoutError"
    assert "VerifierTimeoutError" in trial.paths.exception_message_path.read_text()


def _scrub_trial(tmp_path: Path, agent, user_agent=None) -> SingleStepTrial:
    trial = _single_step_trial(tmp_path)
    trial.config = SimpleNamespace(
        agent=AgentConfig(),
        user_agent=AgentConfig() if user_agent is not None else None,
        verifier=SimpleNamespace(env={}),
    )
    trial.agent = agent
    trial.user_agent = user_agent
    trial.task.config.verifier.env = {}
    trial.paths = SimpleNamespace(trial_dir=tmp_path)
    return trial


@pytest.fixture
def scrub_trial(tmp_path: Path) -> SingleStepTrial:
    agent = SimpleNamespace(
        extra_env={"DB_PASSWORD": "hunter2"}, mcp_header_env=_NO_MCP_HEADERS
    )
    return _scrub_trial(tmp_path, agent)


@pytest.mark.asyncio
@pytest.mark.parametrize("close_fails", [False, True])
async def test_run_closes_log_handler_before_final_scrub(
    tmp_path: Path,
    scrub_trial: SingleStepTrial,
    close_fails: bool,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    trial = scrub_trial
    trial.config.install_only = False
    trial.config.trial_name = tmp_path.name
    trial.paths.result_path = tmp_path / "result.json"
    trial._result = MagicMock()
    trial._result.model_dump_json.return_value = "{}"
    trial._init_result = MagicMock()
    trial._prepare = AsyncMock()
    trial._close_bridge = AsyncMock()
    log = tmp_path / "trial.log"
    trial.paths.log_path = log
    trial._init_logger()
    handler = trial._log_handler
    assert isinstance(handler, logging.FileHandler)
    trial._run = AsyncMock(side_effect=lambda: trial.logger.error("early hunter2"))

    try:
        with monkeypatch.context() as cleanup_patch:

            async def emit(event: TrialEvent) -> None:
                nonlocal handler
                if event != TrialEvent.END:
                    return
                handler = trial._log_handler
                assert isinstance(handler, logging.FileHandler)
                assert log.read_text() == "early [REDACTED]\n"
                trial.logger.error("end hook hunter2")
                assert log.read_text() == "early [REDACTED]\nend hook hunter2\n"
                assert handler.stream is not None
                handler.stream.write("last flush hunter2\n")
                flush = MagicMock(wraps=handler.flush)
                close = handler.close
                scrub = trial._scrub_jobs_dir

                def close_handler() -> None:
                    assert flush.called
                    close()
                    if close_fails:
                        raise OSError("close failed")

                def scrub_after_close() -> None:
                    assert handler.stream is None
                    assert handler not in trial.logger.handlers
                    scrub()

                cleanup_patch.setattr(handler, "flush", flush)
                cleanup_patch.setattr(handler, "close", close_handler)
                cleanup_patch.setattr(trial, "_scrub_jobs_dir", scrub_after_close)

            trial._emit = AsyncMock(side_effect=emit)
            if close_fails:
                with pytest.raises(OSError, match="close failed"):
                    await trial.run()
            else:
                await trial.run()
        assert log.read_text() == (
            "early [REDACTED]\nend hook [REDACTED]\nlast flush [REDACTED]\n"
        )
    finally:
        handler = trial._log_handler or handler
        trial.logger.removeHandler(handler)
        handler.close()


@pytest.mark.parametrize("root_symlink", [False, True])
def test_scrub_does_not_traverse_symlinked_directories(
    tmp_path: Path, scrub_trial: SingleStepTrial, root_symlink: bool
) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    outside_file = outside / "secret.txt"
    outside_file.write_text("hunter2")
    trial_dir = tmp_path / "trial"
    if root_symlink:
        trial_dir.symlink_to(outside, target_is_directory=True)
    else:
        trial_dir.mkdir()
        (trial_dir / "linked_dir").symlink_to(outside, target_is_directory=True)
        (trial_dir / "linked_file").symlink_to(outside_file)
        (trial_dir / "local.txt").write_text("hunter2")

    scrub_trial.paths.trial_dir = trial_dir
    scrub_trial._scrub_jobs_dir()

    assert outside_file.read_text() == "hunter2"
    if not root_symlink:
        assert (trial_dir / "local.txt").read_text() == "[REDACTED]"
        assert (trial_dir / "linked_dir").is_symlink()
        assert (trial_dir / "linked_file").is_symlink()


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="Requires POSIX FIFOs")
def test_scrub_skips_fifo_without_opening(
    tmp_path: Path, scrub_trial: SingleStepTrial, monkeypatch: pytest.MonkeyPatch
) -> None:
    fifo = tmp_path / "pipe"
    os.mkfifo(fifo)
    output = tmp_path / "output.txt"
    output.write_text("hunter2")
    os_open = os.open
    path_open = Path.open

    def guarded_os_open(path, *args, **kwargs):
        assert Path(path) != fifo, "Scrubber attempted to open a FIFO"
        return os_open(path, *args, **kwargs)

    def guarded_path_open(path, *args, **kwargs):
        assert path != fifo, "Scrubber attempted to open a FIFO"
        return path_open(path, *args, **kwargs)

    monkeypatch.setattr(os, "open", guarded_os_open)
    monkeypatch.setattr(Path, "open", guarded_path_open)

    scrub_trial._scrub_jobs_dir()

    assert fifo.is_fifo()
    assert output.read_text() == "[REDACTED]"


def test_scrub_skips_files_larger_than_byte_limit(
    tmp_path: Path, scrub_trial: SingleStepTrial, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(trial_module, "_MAX_SCRUB_FILE_BYTES", 7)
    oversized = tmp_path / "oversized.txt"
    oversized.write_text("hunter2!")
    output = tmp_path / "output.txt"
    output.write_text("hunter2")

    scrub_trial._scrub_jobs_dir()

    assert oversized.read_text() == "hunter2!"
    assert output.read_text() == "[REDACTED]"


def test_scrub_file_count_limit_spans_directories(
    tmp_path: Path, scrub_trial: SingleStepTrial, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(trial_module, "_MAX_SCRUB_FILES", 1)
    outputs = [tmp_path / name / "output.txt" for name in ("first", "second")]
    for output in outputs:
        output.parent.mkdir()
        output.write_text("hunter2")

    scrub_trial._scrub_jobs_dir()

    assert sorted(output.read_text() for output in outputs) == [
        "[REDACTED]",
        "hunter2",
    ]


def test_scrub_atomic_rewrite_preserves_mode_and_cleans_up(
    tmp_path: Path, scrub_trial: SingleStepTrial
) -> None:
    output = tmp_path / "output.txt"
    output.write_text("hunter2")
    output.chmod(0o751)
    original = output.stat()

    scrub_trial._scrub_jobs_dir()

    rewritten = output.stat()
    assert output.read_text() == "[REDACTED]"
    assert stat.S_IMODE(rewritten.st_mode) == 0o751
    assert not os.path.samestat(original, rewritten)
    assert list(tmp_path.iterdir()) == [output]


def test_scrub_replace_failure_preserves_original_and_removes_temp(
    tmp_path: Path, scrub_trial: SingleStepTrial, monkeypatch: pytest.MonkeyPatch
) -> None:
    output = tmp_path / "output.txt"
    output.write_text("hunter2")

    def fail_replace(source, destination) -> None:
        assert Path(destination) == output
        assert Path(source).parent == output.parent
        assert Path(source).read_text() == "[REDACTED]"
        raise OSError("replace failed")

    replace = MagicMock(side_effect=fail_replace)
    monkeypatch.setattr(os, "replace", replace)

    scrub_trial._scrub_jobs_dir()

    replace.assert_called_once()
    assert output.read_text() == "hunter2"
    assert list(tmp_path.iterdir()) == [output]
    scrub_trial.logger.debug.assert_not_called()


def test_scrub_still_covers_short_env_secrets(
    tmp_path: Path, scrub_trial: SingleStepTrial
) -> None:
    output = tmp_path / "output.txt"
    output.write_text("password=hunter2")

    scrub_trial._scrub_jobs_dir()

    assert output.read_text() == "password=[REDACTED]"


@pytest.mark.parametrize("source", ["host_env", "native_config"])
def test_scrub_mini_swe_agent_resolved_model_key(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, source: str
) -> None:
    secret = "mini-model-secret-value"
    monkeypatch.delenv("MSWEA_API_KEY", raising=False)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    if source == "host_env":
        monkeypatch.setenv("MSWEA_API_KEY", secret)
        config = None
    else:
        config = {"model": {"model_kwargs": {"api_key": secret}}}
    agent = MiniSweAgent(
        logs_dir=tmp_path / "agent",
        model_name="openai/gpt-4o",
        config=config,
    )
    log = tmp_path / "agent" / "mini-swe-agent.txt"
    log.parent.mkdir()
    log.write_text(f"model api key: {secret}\n")

    _scrub_trial(tmp_path, agent)._scrub_jobs_dir()

    assert log.read_text() == "model api key: [REDACTED]\n"


@pytest.mark.asyncio
async def test_finalize_scrubs_mini_swe_agent_log_before_end_hook(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    secret = "mini-model-secret-value"
    monkeypatch.setenv("MSWEA_API_KEY", secret)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    agent = MiniSweAgent(logs_dir=tmp_path / "agent", model_name="openai/gpt-4o")
    trial = _scrub_trial(tmp_path, agent)
    trial.paths.result_path = tmp_path / "result.json"
    trial._result = MagicMock()
    trial._result.model_dump_json.return_value = "{}"
    trial._close_bridge = AsyncMock()
    trial._stop_agent_environment = AsyncMock()
    log = tmp_path / "agent" / "mini-swe-agent.txt"
    log.parent.mkdir()
    log.write_text(f"model api key: {secret}\n")

    async def check_end_hook(event) -> None:
        assert log.read_text() == "model api key: [REDACTED]\n"

    trial._emit = AsyncMock(side_effect=check_end_hook)
    await trial._finalize()

    trial._emit.assert_awaited_once()


def test_scrub_keeps_json_numbers_and_formatting(tmp_path: Path) -> None:
    agent = SimpleNamespace(
        extra_env={"MCP_API_KEY": "12345678"}, mcp_header_env=_NO_MCP_HEADERS
    )
    result = tmp_path / "result.json"
    result.write_text(
        '{\n  "n_input_tokens": 12345678,\n  "key": "12345678",\n'
        '  "text": "\\ud800 x 12345678"\n}\n'
    )
    lines = tmp_path / "trajectory.jsonl"
    lines.write_text('{"tokens":12345678,"text":"12345678"}\n')
    log = tmp_path / "trial.log"
    log.write_text("sent 12345678\n")

    _scrub_trial(tmp_path, agent)._scrub_jobs_dir()

    # Only string tokens change: numbers, layout and escapes stay as written.
    assert result.read_text() == (
        '{\n  "n_input_tokens": 12345678,\n  "key": "[REDACTED]",\n'
        '  "text": "\\ud800 x [REDACTED]"\n}\n'
    )
    assert lines.read_text() == '{"tokens":12345678,"text":"[REDACTED]"}\n'
    assert log.read_text() == "sent [REDACTED]\n"


def test_scrub_covers_text_outside_strings_in_invalid_json(tmp_path: Path) -> None:
    agent = SimpleNamespace(
        extra_env={"MCP_TOKEN": "secret-token-value"}, mcp_header_env=_NO_MCP_HEADERS
    )
    broken = tmp_path / "partial.json"
    broken.write_text('{"token": "secret-token-value", secret-token-value')

    _scrub_trial(tmp_path, agent)._scrub_jobs_dir()

    assert broken.read_text() == '{"token": "[REDACTED]", [REDACTED]'


def test_scrub_isolates_a_cut_off_jsonl_line(tmp_path: Path) -> None:
    agent = SimpleNamespace(
        extra_env={"DB_PASSWORD": "12345678"}, mcp_header_env=_NO_MCP_HEADERS
    )
    lines = tmp_path / "session.jsonl"
    # A cut-off line must not shift string detection on the lines after it.
    lines.write_text('{"text": "cut off\n{"text": "12345678", "tokens": 12345678}\n')

    _scrub_trial(tmp_path, agent)._scrub_jobs_dir()

    assert lines.read_text() == (
        '{"text": "cut off\n{"text": "[REDACTED]", "tokens": 12345678}\n'
    )


def test_scrub_handles_truncated_json_in_linear_time(tmp_path: Path) -> None:
    agent = SimpleNamespace(
        extra_env={"MCP_TOKEN": "12345678"}, mcp_header_env=_NO_MCP_HEADERS
    )
    truncated = tmp_path / "session.jsonl"
    # A killed agent can leave a final line cut off inside an escaped string.
    truncated.write_text(
        '{"token": "12345678"}\n{"output": "12345678' + '\\"x' * 50_000 + "\\"
    )

    started = time.monotonic()
    _scrub_trial(tmp_path, agent)._scrub_jobs_dir()

    assert time.monotonic() - started < 5
    assert truncated.read_text().startswith(
        '{"token": "[REDACTED]"}\n{"output": "[REDACTED]'
    )


def test_scrub_skips_boolean_flags_with_sensitive_names(tmp_path: Path) -> None:
    agent = SimpleNamespace(
        extra_env={
            "CODEX_FORCE_AUTH_JSON": "1",
            "CLAUDE_FORCE_OAUTH": "true",
            "DB_PASSWORD": "hunter2",
        },
        mcp_header_env=_NO_MCP_HEADERS,
    )
    reward = tmp_path / "reward.txt"
    reward.write_text("1\n")
    log = tmp_path / "trial.log"
    log.write_text("2026-10-01 ok=true password=hunter2\n")

    _scrub_trial(tmp_path, agent)._scrub_jobs_dir()

    assert reward.read_text() == "1\n"
    assert log.read_text() == "2026-10-01 ok=true password=[REDACTED]\n"


def _mcp_server(name: str, **headers: str) -> MCPServerConfig:
    return MCPServerConfig(name=name, url="https://example.com/mcp", headers=headers)


def test_scrub_covers_mcp_header_credentials_of_both_agents(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("MCP_TOKEN", "host-token-secret")
    target = ClaudeCode(
        logs_dir=tmp_path / "target",
        mcp_servers=[
            _mcp_server(
                "target", Authorization="Bearer ${MCP_TOKEN}", **{"X-Static": "fixed"}
            )
        ],
    )
    user = Codex(
        logs_dir=tmp_path / "user",
        mcp_servers=[_mcp_server("user", **{"X-Api-Key": "${USER_KEY}"})],
        extra_env={"USER_KEY": "user-key-secret"},
    )
    output = tmp_path / "trial.log"
    output.write_text(
        "Bearer host-token-secret\nhost-token-secret\nuser-key-secret\nfixed\n"
    )

    _scrub_trial(tmp_path, target, user)._scrub_jobs_dir()

    assert output.read_text() == "[REDACTED]\n[REDACTED]\n[REDACTED]\nfixed\n"


def test_scrub_keeps_non_credential_headers_in_acp_bridge_env(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("MCP_TOKEN", "host-token-secret")
    target = ClaudeCode(
        logs_dir=tmp_path / "target",
        model_name="anthropic/claude-sonnet-4-5",
        mcp_servers=[
            _mcp_server(
                "target", Authorization="Bearer ${MCP_TOKEN}", **{"X-Version": "2"}
            )
        ],
    )
    user = SimpleNamespace(extra_env={}, mcp_header_env=_NO_MCP_HEADERS)
    trial = _scrub_trial(tmp_path, target, user)
    trial.bridge = ACPBridge(BridgeConfig(kind=BridgeKind.ACP), target)
    output = tmp_path / "trial.log"
    output.write_text("version 2 with host-token-secret\n")

    trial._scrub_jobs_dir()

    assert output.read_text() == "version 2 with [REDACTED]\n"
