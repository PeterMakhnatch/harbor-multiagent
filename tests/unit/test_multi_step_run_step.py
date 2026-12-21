import contextlib
import os
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from harbor.agents.capabilities import AgentCapabilities
from harbor.agents.installed.base import NonZeroAgentExitCodeError
from harbor.agents.installed.base import AgentAuthenticationError, ApiRateLimitError
from harbor.environments.base import ExecResult
from harbor.llms.base import ContextLengthExceededError
from harbor.models.task.config import (
    TaskConfig,
    StepConfig,
    TaskOS,
    VerifierConfig,
    VerifierEnvironmentMode,
)
from harbor.models.task.paths import TaskPaths
from harbor.models.trial.config import TaskConfig as TrialTaskConfig, TrialConfig
from harbor.models.trial.error_policy import ErrorPolicyOverride
from harbor.models.trial.paths import EnvironmentPaths, TrialPaths
from harbor.models.trial.result import ExceptionInfo, StepResult
from harbor.trial.errors import AgentTimeoutError, VerifierTimeoutError
from harbor.trial.multi_step import MultiStepTrial


def _exception_info() -> ExceptionInfo:
    try:
        raise RuntimeError("prepare failed")
    except RuntimeError as exc:
        return ExceptionInfo.from_exception(exc)


@pytest.mark.asyncio
@pytest.mark.parametrize("mounted", [False, True])
@pytest.mark.parametrize("previous_shared_verifier", [False, True])
async def test_prepare_step_cleans_only_previous_shared_verifier_state(
    mounted: bool,
    previous_shared_verifier: bool,
) -> None:
    trial = object.__new__(MultiStepTrial)
    trial._shared_verifier_dirs_need_reset = previous_shared_verifier
    trial.agent_environment = MagicMock()
    trial.agent_environment.auto_mounting = mounted
    trial.agent_environment.is_path_mounted = MagicMock(return_value=mounted)
    trial.agent_environment.with_default_user.return_value = contextlib.nullcontext()
    trial._step_agent_user = MagicMock(return_value=None)

    events: list[str] = []
    trial._reset_agent_logs_for_step = AsyncMock(
        side_effect=lambda **_kwargs: events.append("agent-logs")
    )
    trial._reset_shared_step_verifier_dirs = AsyncMock(
        side_effect=lambda: events.append("verifier-dirs")
    )
    trial._upload_step_workdir = AsyncMock(
        side_effect=lambda _step: events.append("workdir") or "/app"
    )
    trial._run_step_setup = AsyncMock(side_effect=lambda *_args: events.append("setup"))
    trial._run_step_healthcheck = AsyncMock(
        side_effect=lambda *_args: events.append("healthcheck")
    )

    step = StepConfig(name="setup")
    step_result = StepResult(step_name=step.name)

    await trial._prepare_step(step, step_result, resume=False)

    expected_events = ["agent-logs"]
    if previous_shared_verifier:
        expected_events.append("verifier-dirs")
    expected_events.extend(["workdir", "setup", "healthcheck"])

    assert events == expected_events
    assert trial._shared_verifier_dirs_need_reset is False
    if previous_shared_verifier:
        trial._reset_shared_step_verifier_dirs.assert_awaited_once_with()
    else:
        trial._reset_shared_step_verifier_dirs.assert_not_awaited()


@pytest.mark.asyncio
async def test_prepare_failure_archives_without_running_agent_or_collecting_artifacts() -> (
    None
):
    trial = object.__new__(MultiStepTrial)
    trial.logger = MagicMock()
    trial.config = SimpleNamespace(
        agent=SimpleNamespace(resume_trajectory=False, load_trajectory=None)
    )
    trial._create_step_dirs = MagicMock()

    async def fail_prepare(
        _step: StepConfig, step_result: StepResult, *, resume: bool = False
    ) -> None:
        step_result.exception_info = _exception_info()

    trial._prepare_step = AsyncMock(side_effect=fail_prepare)
    trial._run_step_agent = AsyncMock()
    trial._upload_agent_logs = AsyncMock()
    trial._archive_step_outputs = MagicMock()
    trial._collect_step_artifacts = AsyncMock()

    step = StepConfig(name="setup")
    step_result = StepResult(step_name=step.name)

    await trial._run_step(step, step_result, index=1, total=2)

    assert step_result.exception_info is not None
    trial._run_step_agent.assert_not_awaited()
    trial._upload_agent_logs.assert_not_awaited()
    trial._archive_step_outputs.assert_called_once_with(step)
    trial._collect_step_artifacts.assert_not_awaited()


@pytest.mark.asyncio
async def test_run_step_collects_artifacts_before_verifier() -> None:
    trial = object.__new__(MultiStepTrial)
    trial.logger = MagicMock()
    events: list[str] = []
    stop_main_flags: list[bool] = []

    async def collect_step_artifacts(
        _step: StepConfig, *, stop_main_before_sidecars: bool
    ) -> Path:
        events.append("collect")
        stop_main_flags.append(stop_main_before_sidecars)
        return Path("/tmp/artifacts")

    async def run_step_verifier(*args, **kwargs) -> None:
        events.append("verify")

    trial.config = SimpleNamespace(
        verifier=SimpleNamespace(disable=False),
        agent=SimpleNamespace(resume_trajectory=False, load_trajectory=None),
    )
    trial.task = SimpleNamespace(config=TaskConfig())
    trial._create_step_dirs = MagicMock()
    trial._prepare_step = AsyncMock()
    trial._run_step_agent = AsyncMock()
    trial._upload_agent_logs = AsyncMock()
    trial._collect_step_artifacts = AsyncMock(side_effect=collect_step_artifacts)
    trial._run_step_verifier = AsyncMock(side_effect=run_step_verifier)
    trial._archive_step_outputs = MagicMock()

    step = StepConfig(name="agent")
    step_result = StepResult(step_name=step.name)

    await trial._run_step(step, step_result, index=1, total=1)

    assert events == ["collect", "verify"]
    # Shared mode keeps the main service running for the verifier.
    assert stop_main_flags == [False]
    trial._run_step_verifier.assert_awaited_once_with(
        step,
        step_result,
        artifacts_dir=Path("/tmp/artifacts"),
        mode=VerifierEnvironmentMode.SHARED,
    )
    trial._archive_step_outputs.assert_called_once_with(step, preserve_agent=False)


@pytest.mark.asyncio
async def test_run_step_stops_final_separate_step_before_verifier() -> None:
    trial = object.__new__(MultiStepTrial)
    trial.logger = MagicMock()
    events: list[str] = []
    stop_main_flags: list[bool] = []

    async def collect_step_artifacts(
        _step: StepConfig, *, stop_main_before_sidecars: bool
    ) -> Path:
        events.append("collect")
        stop_main_flags.append(stop_main_before_sidecars)
        return Path("/tmp/artifacts")

    async def stop_agent_environment() -> None:
        events.append("stop")

    async def run_step_verifier(*args, **kwargs) -> None:
        events.append("verify")

    trial.config = SimpleNamespace(
        verifier=SimpleNamespace(disable=False),
        agent=SimpleNamespace(resume_trajectory=False, load_trajectory=None),
    )
    trial.task = SimpleNamespace(config=TaskConfig())
    trial._create_step_dirs = MagicMock()
    trial._prepare_step = AsyncMock()
    trial._run_step_agent = AsyncMock()
    trial._upload_agent_logs = AsyncMock()
    trial._collect_step_artifacts = AsyncMock(side_effect=collect_step_artifacts)
    trial._stop_agent_environment = AsyncMock(side_effect=stop_agent_environment)
    trial._run_step_verifier = AsyncMock(side_effect=run_step_verifier)
    trial._archive_step_outputs = MagicMock()

    step = StepConfig(
        name="agent",
        verifier=VerifierConfig(environment_mode=VerifierEnvironmentMode.SEPARATE),
    )
    step_result = StepResult(step_name=step.name)

    await trial._run_step(step, step_result, index=2, total=2)

    assert events == ["collect", "stop", "verify"]
    # Final separate step: main may be stopped before sidecar collection.
    assert stop_main_flags == [True]
    trial._run_step_verifier.assert_awaited_once_with(
        step,
        step_result,
        artifacts_dir=Path("/tmp/artifacts"),
        mode=VerifierEnvironmentMode.SEPARATE,
    )
    trial._archive_step_outputs.assert_called_once_with(step, preserve_agent=False)


@pytest.mark.asyncio
async def test_run_step_preserves_agent_dir_when_next_step_resumes() -> None:
    trial = object.__new__(MultiStepTrial)
    trial.logger = MagicMock()
    first = StepConfig(name="first")
    trial.config = SimpleNamespace(
        verifier=SimpleNamespace(disable=True),
        agent=SimpleNamespace(resume_trajectory=True, load_trajectory=None),
    )
    trial.task = SimpleNamespace(config=TaskConfig())
    trial._create_step_dirs = MagicMock()
    trial._prepare_step = AsyncMock()
    trial._run_step_agent = AsyncMock()
    trial._upload_agent_logs = AsyncMock()
    trial._collect_step_artifacts = AsyncMock(return_value=Path("/tmp/artifacts"))
    trial._run_step_verifier = AsyncMock()
    trial._archive_step_outputs = MagicMock()

    step_result = StepResult(step_name=first.name)

    await trial._run_step(first, step_result, index=1, total=2)

    trial._archive_step_outputs.assert_called_once_with(first, preserve_agent=True)


@pytest.mark.asyncio
async def test_run_step_stops_final_separate_step_when_verifier_disabled() -> None:
    trial = object.__new__(MultiStepTrial)
    trial.logger = MagicMock()
    events: list[str] = []
    stop_main_flags: list[bool] = []

    async def collect_step_artifacts(
        _step: StepConfig, *, stop_main_before_sidecars: bool
    ) -> Path:
        events.append("collect")
        stop_main_flags.append(stop_main_before_sidecars)
        return Path("/tmp/artifacts")

    async def stop_agent_environment() -> None:
        events.append("stop")

    async def run_step_verifier(*args, **kwargs) -> None:
        events.append("verify")

    def archive_step_outputs(
        _step: StepConfig, *, preserve_agent: bool = False
    ) -> None:
        events.append("archive")

    trial.config = SimpleNamespace(
        verifier=SimpleNamespace(disable=True),
        agent=SimpleNamespace(resume_trajectory=False, load_trajectory=None),
    )
    trial.task = SimpleNamespace(config=TaskConfig())
    trial._create_step_dirs = MagicMock()
    trial._prepare_step = AsyncMock()
    trial._run_step_agent = AsyncMock()
    trial._upload_agent_logs = AsyncMock()
    trial._collect_step_artifacts = AsyncMock(side_effect=collect_step_artifacts)
    trial._stop_agent_environment = AsyncMock(side_effect=stop_agent_environment)
    trial._run_step_verifier = AsyncMock(side_effect=run_step_verifier)
    trial._archive_step_outputs = MagicMock(side_effect=archive_step_outputs)

    step = StepConfig(
        name="agent",
        verifier=VerifierConfig(environment_mode=VerifierEnvironmentMode.SEPARATE),
    )
    step_result = StepResult(step_name=step.name)

    await trial._run_step(step, step_result, index=2, total=2)

    assert events == ["collect", "stop", "verify", "archive"]
    assert stop_main_flags == [True]
    trial._run_step_verifier.assert_awaited_once_with(
        step,
        step_result,
        artifacts_dir=Path("/tmp/artifacts"),
        mode=VerifierEnvironmentMode.SEPARATE,
    )


@pytest.mark.asyncio
async def test_run_step_verifier_returns_when_verifier_disabled() -> None:
    trial = object.__new__(MultiStepTrial)
    trial._shared_verifier_dirs_need_reset = False
    trial.config = SimpleNamespace(
        verifier=SimpleNamespace(disable=True),
        agent=SimpleNamespace(resume_trajectory=False),
    )
    trial._emit = AsyncMock()
    trial._run_shared_verifier = AsyncMock()
    trial._run_separate_verifier = AsyncMock()

    step = StepConfig(name="agent")
    step_result = StepResult(step_name=step.name)

    await trial._run_step_verifier(
        step,
        step_result,
        artifacts_dir=Path("/tmp/artifacts"),
        mode=VerifierEnvironmentMode.SHARED,
    )

    assert step_result.verifier is None
    trial._emit.assert_not_awaited()
    trial._run_shared_verifier.assert_not_awaited()
    trial._run_separate_verifier.assert_not_awaited()
    assert trial._shared_verifier_dirs_need_reset is False


@pytest.mark.parametrize("mode", list(VerifierEnvironmentMode))
@pytest.mark.parametrize(
    ("error", "grade"),
    [
        (ContextLengthExceededError("budget exhausted"), True),
        (ApiRateLimitError("rate limited"), True),
        (AgentAuthenticationError("bad credentials"), False),
    ],
)
@pytest.mark.parametrize("override_grade", [None, False, True])
async def test_step_error_policy_controls_grading(
    mode, error, grade, override_grade
) -> None:
    trial = object.__new__(MultiStepTrial)
    trial.config = TrialConfig(task=TrialTaskConfig(path=Path(".")))
    if override_grade is not None:
        trial.config.override_error_policy = {
            type(error).__name__: ErrorPolicyOverride(should_grade=override_grade)
        }
        grade = override_grade
    trial._emit = AsyncMock()
    trial._step_verifier_user = MagicMock(return_value=None)
    trial._step_verifier_timeout_sec = MagicMock(return_value=10)
    trial._reset_shared_step_verifier_dirs = AsyncMock()
    trial._run_shared_verifier = AsyncMock()
    trial._run_separate_verifier = AsyncMock()
    step = StepConfig(name="agent")
    result = StepResult(step_name=step.name)

    trial.task = MagicMock()
    trial._step_agent_timeout_sec = MagicMock(return_value=10)
    trial._step_agent_user = MagicMock(return_value=None)
    trial._run_agent_phase = AsyncMock(side_effect=error)
    trial._sync_agent_output = AsyncMock()
    await trial._run_step_agent(step, result, resume=False)

    await trial._run_step_verifier(step, result, artifacts_dir=Path("."), mode=mode)

    assert (result.verifier is not None) is grade
    verifier = (
        trial._run_shared_verifier
        if mode == VerifierEnvironmentMode.SHARED
        else trial._run_separate_verifier
    )
    assert verifier.await_count == int(grade)
    assert result.exception_info.exception_type == type(error).__name__


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", list(VerifierEnvironmentMode))
async def test_step_verifier_error_replaces_graded_agent_error(mode) -> None:
    trial = object.__new__(MultiStepTrial)
    trial.config = TrialConfig(task=TrialTaskConfig(path=Path(".")))
    trial._emit = AsyncMock()
    trial._step_verifier_user = MagicMock(return_value=None)
    trial._step_verifier_timeout_sec = MagicMock(return_value=10)
    trial._reset_shared_step_verifier_dirs = AsyncMock()
    error = VerifierTimeoutError("Verifier execution timed out after 10 seconds")
    trial._run_shared_verifier = AsyncMock(side_effect=error)
    trial._run_separate_verifier = AsyncMock(side_effect=error)
    step = StepConfig(name="agent")
    result = StepResult(step_name=step.name)

    trial.task = MagicMock()
    trial._step_agent_timeout_sec = MagicMock(return_value=10)
    trial._step_agent_user = MagicMock(return_value=None)
    trial._run_agent_phase = AsyncMock(
        side_effect=AgentTimeoutError("Agent execution timed out after 10 seconds")
    )
    trial._sync_agent_output = AsyncMock()
    await trial._run_step_agent(step, result, resume=False)

    await trial._run_step_verifier(step, result, artifacts_dir=Path("."), mode=mode)

    assert result.verifier_result is None
    assert result.exception_info.exception_type == "VerifierTimeoutError"


@pytest.mark.asyncio
async def test_separate_verifier_does_not_mark_agent_verifier_dirs_for_cleanup() -> (
    None
):
    trial = object.__new__(MultiStepTrial)
    trial._shared_verifier_dirs_need_reset = False
    trial.config = TrialConfig(task=TrialTaskConfig(path=Path(".")))
    trial._emit = AsyncMock()
    trial._step_verifier_user = MagicMock(return_value=None)
    trial._step_verifier_timeout_sec = MagicMock(return_value=10)
    trial._reset_shared_step_verifier_dirs = AsyncMock()
    trial._run_shared_verifier = AsyncMock()
    trial._run_separate_verifier = AsyncMock(return_value=MagicMock())

    step = StepConfig(
        name="agent",
        verifier=VerifierConfig(environment_mode=VerifierEnvironmentMode.SEPARATE),
    )
    step_result = StepResult(step_name=step.name)

    await trial._run_step_verifier(
        step,
        step_result,
        artifacts_dir=Path("/tmp/artifacts"),
        mode=VerifierEnvironmentMode.SEPARATE,
    )

    trial._reset_shared_step_verifier_dirs.assert_not_awaited()
    trial._run_separate_verifier.assert_awaited_once()
    assert trial._shared_verifier_dirs_need_reset is False


@pytest.mark.asyncio
async def test_mixed_verifier_modes_clean_only_after_shared_verification() -> None:
    trial = object.__new__(MultiStepTrial)
    trial._shared_verifier_dirs_need_reset = False
    trial.config = TrialConfig(task=TrialTaskConfig(path=Path(".")))
    trial.agent_environment = MagicMock()
    trial.agent_environment.with_default_user.return_value = contextlib.nullcontext()
    trial._emit = AsyncMock()
    trial._step_agent_user = MagicMock(return_value=None)
    trial._step_verifier_user = MagicMock(return_value=None)
    trial._step_verifier_timeout_sec = MagicMock(return_value=10)
    trial._reset_agent_logs_for_step = AsyncMock()
    trial._upload_step_workdir = AsyncMock(return_value="/app")
    trial._run_step_setup = AsyncMock()
    trial._run_step_healthcheck = AsyncMock()
    trial._reset_shared_step_verifier_dirs = AsyncMock()
    trial._run_shared_verifier = AsyncMock(return_value=MagicMock())
    trial._run_separate_verifier = AsyncMock(return_value=MagicMock())

    shared_step = StepConfig(name="shared")
    separate_step = StepConfig(
        name="separate",
        verifier=VerifierConfig(environment_mode=VerifierEnvironmentMode.SEPARATE),
    )
    next_shared_step = StepConfig(name="next-shared")

    await trial._run_step_verifier(
        shared_step,
        StepResult(step_name=shared_step.name),
        artifacts_dir=Path("/tmp/artifacts"),
        mode=VerifierEnvironmentMode.SHARED,
    )
    await trial._prepare_step(
        separate_step,
        StepResult(step_name=separate_step.name),
        resume=False,
    )

    # The separate step cleans the preceding shared verifier's state even though
    # its own verifier will run elsewhere.
    assert trial._reset_shared_step_verifier_dirs.await_count == 2
    assert trial._shared_verifier_dirs_need_reset is False

    await trial._run_step_verifier(
        separate_step,
        StepResult(step_name=separate_step.name),
        artifacts_dir=Path("/tmp/artifacts"),
        mode=VerifierEnvironmentMode.SEPARATE,
    )
    await trial._prepare_step(
        next_shared_step,
        StepResult(step_name=next_shared_step.name),
        resume=False,
    )

    # The following shared step preserves agent-owned /tests because the preceding
    # separate verifier did not put verifier state in the agent environment.
    assert trial._reset_shared_step_verifier_dirs.await_count == 2
    assert trial._shared_verifier_dirs_need_reset is False


@pytest.mark.asyncio
async def test_run_step_verifier_records_verifier_errors() -> None:
    trial = object.__new__(MultiStepTrial)
    trial._shared_verifier_dirs_need_reset = False
    trial.config = TrialConfig(task=TrialTaskConfig(path=Path(".")))
    trial._emit = AsyncMock()
    trial._step_verifier_user = MagicMock(return_value=None)
    trial._step_verifier_timeout_sec = MagicMock(return_value=10)
    trial._reset_shared_step_verifier_dirs = AsyncMock()
    trial._run_shared_verifier = AsyncMock(side_effect=RuntimeError("missing reward"))

    step = StepConfig(name="agent")
    step_result = StepResult(step_name=step.name)

    await trial._run_step_verifier(
        step,
        step_result,
        artifacts_dir=Path("/tmp/artifacts"),
        mode=VerifierEnvironmentMode.SHARED,
    )

    assert step_result.exception_info is not None
    assert step_result.exception_info.exception_type == "RuntimeError"
    assert step_result.verifier is not None
    assert step_result.verifier.finished_at is not None
    assert trial._shared_verifier_dirs_need_reset is True


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("agent_error", "exception_type"),
    [
        (AgentTimeoutError("timed out"), "AgentTimeoutError"),
        (NonZeroAgentExitCodeError("exit 1"), "NonZeroAgentExitCodeError"),
    ],
)
async def test_run_step_agent_records_recoverable_agent_errors(
    agent_error: Exception,
    exception_type: str,
) -> None:
    trial = object.__new__(MultiStepTrial)
    trial.task = MagicMock()
    trial.task.step_instruction.return_value = "do the step"
    trial._step_agent_timeout_sec = MagicMock(return_value=10)
    trial._step_agent_user = MagicMock(return_value="agent")
    trial.config = TrialConfig(task=TrialTaskConfig(path=Path(".")))
    trial._run_agent_phase = AsyncMock(side_effect=agent_error)
    trial._sync_agent_output = AsyncMock()

    step = StepConfig(name="agent")
    step_result = StepResult(step_name=step.name)

    await trial._run_step_agent(step, step_result, resume=False)

    assert step_result.exception_info is not None
    assert step_result.exception_info.exception_type == exception_type
    trial._sync_agent_output.assert_awaited_once_with(step_result)


@pytest.mark.asyncio
async def test_run_step_agent_uses_resume() -> None:
    trial = object.__new__(MultiStepTrial)
    trial.task = MagicMock()
    trial.task.step_instruction.return_value = "continue the work"
    current = StepResult(step_name="agent")
    trial._step_agent_timeout_sec = MagicMock(return_value=10)
    trial._step_agent_user = MagicMock(return_value="agent")
    trial._run_agent_phase = AsyncMock()
    trial._sync_agent_output = AsyncMock()

    step = StepConfig(name="agent")

    await trial._run_step_agent(step, current, resume=True)

    trial._run_agent_phase.assert_awaited_once_with(
        target=current,
        instruction="continue the work",
        timeout_sec=10,
        user="agent",
        step_cfg=step,
        resume=True,
        load=False,
    )
    trial._sync_agent_output.assert_awaited_once_with(current)


@pytest.mark.asyncio
async def test_run_step_agent_uses_load() -> None:
    trial = object.__new__(MultiStepTrial)
    trial.task = MagicMock()
    trial.task.step_instruction.return_value = "pick up the prior session"
    current = StepResult(step_name="agent")
    trial._step_agent_timeout_sec = MagicMock(return_value=10)
    trial._step_agent_user = MagicMock(return_value="agent")
    trial._run_agent_phase = AsyncMock()
    trial._sync_agent_output = AsyncMock()

    step = StepConfig(name="agent")

    await trial._run_step_agent(step, current, resume=False, load=True)

    trial._run_agent_phase.assert_awaited_once_with(
        target=current,
        instruction="pick up the prior session",
        timeout_sec=10,
        user="agent",
        step_cfg=step,
        resume=False,
        load=True,
    )


def test_step_loads_only_first_step() -> None:
    trial = object.__new__(MultiStepTrial)

    trial._load_trajectory = Path("s.jsonl")
    assert trial._step_loads(1) is True
    assert trial._step_loads(2) is False

    trial._load_trajectory = None
    assert trial._step_loads(1) is False


def test_validate_resume_support_rejects_unsupported_agent() -> None:
    trial = object.__new__(MultiStepTrial)
    trial.config = SimpleNamespace(agent=SimpleNamespace(resume_trajectory=True))
    trial.task = SimpleNamespace(
        config=TaskConfig(steps=[StepConfig(name="a"), StepConfig(name="b")])
    )
    trial.agent = MagicMock(capabilities=AgentCapabilities())
    trial.agent.name.return_value = "no-resume"

    with pytest.raises(ValueError, match="does not support resume"):
        trial._validate_resume_support()


def test_validate_resume_support_ignores_single_entry_steps() -> None:
    trial = object.__new__(MultiStepTrial)
    trial.config = SimpleNamespace(agent=SimpleNamespace(resume_trajectory=True))
    trial.task = SimpleNamespace(config=TaskConfig(steps=[StepConfig(name="only")]))
    trial.agent = MagicMock(capabilities=AgentCapabilities())

    trial._validate_resume_support()


def test_step_resumes_only_after_first_step() -> None:
    trial = object.__new__(MultiStepTrial)

    trial.config = SimpleNamespace(agent=SimpleNamespace(resume_trajectory=True))
    assert trial._step_resumes(1) is False
    assert trial._step_resumes(2) is True

    trial.config = SimpleNamespace(agent=SimpleNamespace(resume_trajectory=False))
    assert trial._step_resumes(1) is False
    assert trial._step_resumes(2) is False


@pytest.mark.parametrize(
    "actual", [float("nan"), float("inf"), float("-inf"), True, False, None, "bad"]
)
def test_min_reward_failure_rejects_invalid_actual(actual) -> None:
    failure = MultiStepTrial._min_reward_failure({"reward": actual}, 0.5)

    assert failure == f"reward={actual!r} is not a finite number (min_reward 0.5)"


@pytest.mark.parametrize("rewards", [None, {}, {"other": 1.0}])
def test_min_reward_failure_rejects_missing_reward(rewards) -> None:
    assert MultiStepTrial._min_reward_failure(rewards, 0.5) is not None


@pytest.mark.parametrize(
    "threshold", [True, False, float("nan"), float("inf"), float("-inf")]
)
@pytest.mark.parametrize("named", [False, True])
def test_min_reward_failure_rejects_invalid_threshold(threshold, named: bool) -> None:
    with pytest.raises(ValueError):
        MultiStepTrial._min_reward_failure(
            {"reward": 1.0}, {"reward": threshold} if named else threshold
        )


@pytest.mark.parametrize("actual", [1, 0.5, 0.75, 10**400])
def test_min_reward_failure_accepts_finite_sufficient_reward(actual) -> None:
    assert MultiStepTrial._min_reward_failure({"reward": actual}, 0.5) is None


def test_invalid_threshold_raises_even_after_an_unmet_threshold() -> None:
    with pytest.raises(ValueError):
        MultiStepTrial._min_reward_failure({"first": 0}, {"first": 1, "second": True})


def _workdir_trial(
    tmp_path: Path, task_os: TaskOS, pwd: ExecResult
) -> tuple[MultiStepTrial, Path]:
    trial = object.__new__(MultiStepTrial)
    trial.task = SimpleNamespace(paths=TaskPaths(tmp_path))
    trial.agent_environment = SimpleNamespace(
        os=task_os, exec=AsyncMock(return_value=pwd), upload_dir=AsyncMock()
    )
    source = trial.task.paths.step_workdir_dir("first")
    source.mkdir(parents=True)
    return trial, source


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("return_code", "stdout"),
    [
        (1, "/app\n"),
        (0, None),
        (0, ""),
        (0, " \n"),
        (0, "relative/app\n"),
        (0, "/app\n/other\n"),
        (0, "/app\r/other\n"),
        (0, "/app\0other\n"),
    ],
)
async def test_upload_step_workdir_rejects_invalid_pwd(
    tmp_path: Path, return_code: int, stdout: str | None
) -> None:
    trial, _ = _workdir_trial(
        tmp_path, TaskOS.LINUX, ExecResult(return_code=return_code, stdout=stdout)
    )

    with pytest.raises(RuntimeError):
        await trial._upload_step_workdir(StepConfig(name="first"))

    trial.agent_environment.upload_dir.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("task_os", "stdout", "expected"),
    [
        (TaskOS.LINUX, "/\n", "/"),
        (TaskOS.LINUX, "/app\n", "/app"),
        (TaskOS.WINDOWS, "C:\\app\r\n", "C:\\app"),
        (TaskOS.WINDOWS, "C:/\r\n", "C:/"),
    ],
)
async def test_upload_step_workdir_accepts_absolute_pwd(
    tmp_path: Path, task_os: TaskOS, stdout: str, expected: str
) -> None:
    trial, source = _workdir_trial(
        tmp_path, task_os, ExecResult(return_code=0, stdout=stdout)
    )

    assert await trial._upload_step_workdir(StepConfig(name="first")) == expected
    trial.agent_environment.upload_dir.assert_awaited_once_with(
        source_dir=source, target_dir=expected
    )


def test_move_agent_dir_to_step_rejects_redirected_source(tmp_path: Path) -> None:
    trial = object.__new__(MultiStepTrial)
    trial.paths = TrialPaths(tmp_path / "trial")
    trial.paths.mkdir()
    trial._artifact_handler = MagicMock()
    outside = tmp_path / "outside"
    outside.mkdir()
    marker = outside / "session.jsonl"
    marker.write_text("keep")
    trial.paths.agent_dir.rmdir()
    trial.paths.agent_dir.symlink_to(outside, target_is_directory=True)

    with pytest.raises(ValueError):
        trial._move_agent_dir_to_step(StepConfig(name="first"))

    trial._artifact_handler.move_dir_contents.assert_not_called()
    assert marker.read_text() == "keep"


def test_move_agent_dir_to_step_rejects_invalid_destination(tmp_path: Path) -> None:
    trial = object.__new__(MultiStepTrial)
    trial.paths = TrialPaths(tmp_path)
    trial.paths.mkdir()
    trial._artifact_handler = MagicMock()
    source = trial.paths.agent_dir / "session.jsonl"
    source.write_text("session")
    destination = trial.paths.step_agent_dir("first")
    destination.parent.mkdir(parents=True)
    destination.write_text("keep")

    with pytest.raises(ValueError):
        trial._move_agent_dir_to_step(StepConfig(name="first"))

    trial._artifact_handler.move_dir_contents.assert_not_called()
    assert source.read_text() == "session"
    assert destination.read_text() == "keep"


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="FIFOs are not supported")
def test_copy_agent_dir_to_step_skips_nested_fifo(tmp_path: Path) -> None:
    trial = object.__new__(MultiStepTrial)
    trial.paths = TrialPaths(tmp_path)
    trial.paths.mkdir()
    nested = trial.paths.agent_dir / "nested"
    nested.mkdir()
    (nested / "session.jsonl").write_text("session")
    fifo = nested / "pipe"
    os.mkfifo(fifo)

    trial._copy_agent_dir_to_step(StepConfig(name="first"))

    copied = trial.paths.step_agent_dir("first") / "nested"
    assert (copied / "session.jsonl").read_text() == "session"
    assert not (copied / "pipe").exists()
    assert fifo.is_fifo()


def test_archive_step_outputs_can_preserve_live_agent_dir(tmp_path: Path) -> None:
    trial = object.__new__(MultiStepTrial)
    trial.paths = TrialPaths(tmp_path)
    trial.agent_env_paths = EnvironmentPaths()
    trial._artifact_handler = MagicMock()

    trial.paths.mkdir()
    (trial.paths.agent_dir / "session.jsonl").write_text("{}")
    (trial.paths.verifier_dir / "reward.txt").write_text("1")

    def move_dir_contents(src: Path, dst: Path) -> None:
        from harbor.trial.artifact_handler import ArtifactHandler

        ArtifactHandler.move_dir_contents(src, dst)

    trial._artifact_handler.move_dir_contents.side_effect = move_dir_contents

    trial._archive_step_outputs(StepConfig(name="first"), preserve_agent=True)

    assert (trial.paths.agent_dir / "session.jsonl").read_text() == "{}"
    assert (trial.paths.step_agent_dir("first") / "session.jsonl").read_text() == "{}"
    assert not (trial.paths.verifier_dir / "reward.txt").exists()
