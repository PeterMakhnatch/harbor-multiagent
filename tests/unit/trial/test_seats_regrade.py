"""SeatsRegradeTrial against mocked environments: no Docker daemon is called."""

import contextlib
import json
import os
import re
import shutil
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from harbor.environments.base import ExecResult
from harbor.models.agent.context import AgentContext
from harbor.models.environment_type import EnvironmentType
from harbor.models.task.config import VerifierEnvironmentMode
from harbor.models.task.id import LocalTaskId
from harbor.models.task.task import Task
from harbor.models.trial.config import (
    EnvironmentConfig,
    Participant,
    SourceTrialConfig,
    TaskConfig,
    TrialConfig,
)
from harbor.models.trial.error_policy import ErrorPolicyOverride
from harbor.models.trial.paths import TrialPaths
from harbor.models.trial.result import (
    AgentInfo,
    ExceptionInfo,
    SeatResult,
    TrialResult,
)
from harbor.models.verifier.result import VerifierResult
from harbor.trial.regrade import (
    MultiStepRegradeTrial,
    RegradeTrial,
    create_regrade_trial,
    is_seats_source_trial,
    regrade_trial_class,
)
from harbor.trial.seats_regrade import SeatsRegradeTrial

SEATS = ("maya", "raj")
SEPARATE = "[verifier.environment]\n"
AGENTS = "[agents.maya]\n[agents.raj]\nunder_test = false\n"
HOST_ONLY = b"host-only content\n"
CONVENTION_ENTRY = {
    "source": "/logs/artifacts",
    "destination": "artifacts/logs/artifacts",
    "type": "directory",
    "status": "ok",
    "service": None,
}


def _task_dir(
    root: Path,
    *,
    verifier: str = SEPARATE,
    agents: str = AGENTS,
    artifacts: str = "",
    verifier_image: bool = True,
) -> Path:
    task_dir = root / "hello"
    (task_dir / "environment").mkdir(parents=True)
    (task_dir / "environment" / "docker-compose.yaml").write_text(
        "services:\n  main: {}\n  maya: {}\n  raj: {}\n"
    )
    (task_dir / "instruction.md").write_text("Play.\n")
    (task_dir / "instructions").mkdir()
    for seat in SEATS:
        (task_dir / "instructions" / f"{seat}.md").write_text(f"You are {seat}.")
    (task_dir / "tests").mkdir()
    (task_dir / "tests" / "test.sh").write_text("#!/bin/bash\n")
    if verifier_image:
        (task_dir / "tests" / "Dockerfile").write_text("FROM ubuntu:24.04\n")
    (task_dir / "task.toml").write_text(
        f"{artifacts}[agent]\ntimeout_sec = 10\n"
        f"[verifier]\ntimeout_sec = 10\n{verifier}[environment]\n{agents}"
    )
    return task_dir


def _participants() -> list[Participant]:
    return [Participant(seat=seat, name="nop") for seat in SEATS]


def _source_trial(root: Path, task_dir: Path) -> Path:
    trial_dir = root / "source-trial"
    paths = TrialPaths(trial_dir=trial_dir)
    paths.mkdir()
    for seat in SEATS:
        agent_dir = trial_dir / "seats" / seat / "agent"
        agent_dir.mkdir(parents=True)
        (agent_dir / "log.txt").write_text(f"{seat} log\n")
    convention = paths.artifacts_dir / "logs" / "artifacts"
    convention.mkdir(parents=True)
    (convention / "board.json").write_text('{"winner": "maya"}\n')
    paths.artifacts_manifest_path.write_text(json.dumps([CONVENTION_ENTRY]))
    config = TrialConfig(
        task=TaskConfig(path=task_dir),
        trial_name="source-trial",
        trials_dir=root,
        participants=_participants(),
    )
    paths.config_path.write_text(config.model_dump_json(exclude={"agent"}))
    result = TrialResult(
        task_name=task_dir.name,
        trial_name="source-trial",
        trial_uri=trial_dir.resolve().as_uri(),
        task_id=LocalTaskId(path=task_dir),
        task_checksum="recorded",
        config=config,
        agent_info=AgentInfo(name="scripted", version="1.0"),
        verifier_result=VerifierResult(rewards={"maya": 0}),
        seat_results=[
            SeatResult(
                seat="maya",
                under_test=True,
                agent_info=AgentInfo(name="scripted", version="1.0"),
                agent_result=AgentContext(cost_usd=0.5),
            ),
            SeatResult(
                seat="raj",
                under_test=False,
                agent_info=AgentInfo(name="scripted", version="2.0"),
            ),
        ],
    )
    paths.result_path.write_text(result.model_dump_json())
    return trial_dir


def _rewrite_result(source_dir: Path, edit) -> None:
    path = source_dir / "result.json"
    result = TrialResult.model_validate_json(path.read_text())
    edit(result)
    path.write_text(result.model_dump_json())


def _tree(root: Path) -> dict[str, bytes | str | None]:
    """Each entry under root: a file's bytes, a link's target, None for a dir."""

    def entry(path: Path) -> bytes | str | None:
        if path.is_symlink():
            return f"-> {os.readlink(path)}"
        return path.read_bytes() if path.is_file() else None

    return {
        path.relative_to(root).as_posix(): entry(path)
        for path in sorted(root.rglob("*"))
    }


def _mock_env() -> AsyncMock:
    env = AsyncMock()
    env.default_user = None
    env.auto_mounting = True
    env.is_path_mounted = MagicMock(return_value=True)
    env.os.value = "linux"
    env.exec.return_value = ExecResult(stdout="/", stderr="", return_code=0)
    env.validate_network_policy_support = MagicMock()
    env.with_default_user = MagicMock(side_effect=lambda _: contextlib.nullcontext())
    env.scoped_exec_env = MagicMock(side_effect=lambda _: contextlib.nullcontext())
    return env


@pytest.fixture
def envs():
    """The unused agent environment, then the fresh verifier environment."""
    agent_env, verifier_env = _mock_env(), _mock_env()
    created = iter([agent_env, verifier_env])
    with patch(
        "harbor.trial.trial.EnvironmentFactory.create_environment_from_config",
        side_effect=lambda **_: next(created),
    ):
        yield SimpleNamespace(agent=agent_env, verifier=verifier_env)


async def _regrade_trial(
    source_dir: Path, task_dir: Path, root: Path, **config
) -> RegradeTrial:
    return await create_regrade_trial(
        TrialConfig(
            task=TaskConfig(path=task_dir),
            trial_name="regrade-trial",
            trials_dir=root / "regraded",
            participants=_participants(),
            environment=EnvironmentConfig(type=EnvironmentType.DOCKER, delete=False),
            source_trial=SourceTrialConfig(
                action="regrade", type="local", path=source_dir
            ),
            **config,
        )
    )


async def _assert_refused(trial: RegradeTrial, envs, source_dir: Path, match: str):
    """The regrade fails with RegradeError before anything is copied or started."""
    recorded = _tree(source_dir)

    result = await trial.run()

    assert result.exception_info is not None
    assert result.exception_info.exception_type == "RegradeError"
    assert re.search(match, result.exception_info.exception_message)
    assert result.verifier_result is None
    assert not (trial.paths.trial_dir / "seats").exists()
    assert not any(
        HOST_ONLY in path.read_bytes()
        for path in trial.paths.trial_dir.rglob("*")
        if path.is_file()
    )
    envs.verifier.start.assert_not_awaited()
    envs.verifier.upload_dir.assert_not_awaited()
    assert _tree(source_dir) == recorded


async def test_regrades_recorded_seats_in_a_fresh_verifier(tmp_path: Path, envs):
    task_dir = _task_dir(tmp_path)
    source_dir = _source_trial(tmp_path, task_dir)
    # A link inside seats/ is recorded output; the verifier gets its target.
    (source_dir / "seats/raj/agent/latest.txt").symlink_to("log.txt")
    recorded = _tree(source_dir)
    uploads: dict[str, dict[str, bytes | str | None]] = {}

    async def upload_dir(source_dir: Path, target_dir: str) -> None:
        uploads[target_dir] = _tree(Path(source_dir))

    envs.verifier.upload_dir = AsyncMock(side_effect=upload_dir)
    trial = await _regrade_trial(source_dir, task_dir, tmp_path)
    trial.paths.reward_json_path.write_text('{"maya": 1, "raj": 0}')

    result = await trial.run()

    assert type(trial) is SeatsRegradeTrial
    assert result.exception_info is None
    assert result.verifier_result is not None
    assert result.verifier_result.rewards == {"maya": 1, "raj": 0}
    assert result.verifier_environment_mode == VerifierEnvironmentMode.SEPARATE
    assert uploads["/logs/seats"] == {
        "maya": None,
        "maya/agent": None,
        "maya/agent/log.txt": b"maya log\n",
        "raj": None,
        "raj/agent": None,
        "raj/agent/latest.txt": b"raj log\n",
        "raj/agent/log.txt": b"raj log\n",
    }
    assert uploads["/logs/artifacts"] == {"board.json": b'{"winner": "maya"}\n'}
    envs.agent.start.assert_not_awaited()
    envs.agent.exec.assert_not_awaited()
    envs.agent.upload_dir.assert_not_awaited()
    envs.verifier.start.assert_awaited_once()
    envs.verifier.stop.assert_awaited_once()
    assert _tree(source_dir) == recorded

    source = TrialResult.model_validate_json((source_dir / "result.json").read_text())
    saved = TrialResult.model_validate_json(trial.paths.result_path.read_text())
    assert saved.seat_results == source.seat_results
    assert saved.agent_info == source.agent_info
    assert [p.seat for p in saved.config.participants] == list(SEATS)
    assert saved.reward_valid


@pytest.mark.parametrize("override", [None, ErrorPolicyOverride(has_valid_reward=True)])
async def test_seat_errors_keep_their_seat_and_take_the_regrade_policy(
    tmp_path: Path, envs, override: ErrorPolicyOverride | None
):
    task_dir = _task_dir(tmp_path)
    source_dir = _source_trial(tmp_path, task_dir)
    error = ExceptionInfo(
        exception_type="ApiError",
        exception_message="raj lost its provider",
        exception_traceback="",
        occurred_at=datetime.now(timezone.utc),
    )

    def fail_raj(result: TrialResult) -> None:
        assert result.seat_results is not None
        result.seat_results[1].exception_info = error

    _rewrite_result(source_dir, fail_raj)
    trial = await _regrade_trial(
        source_dir,
        task_dir,
        tmp_path,
        override_error_policy={"ApiError": override} if override else {},
    )
    trial.paths.reward_text_path.write_text("1")

    result = await trial.run()

    assert result.seat_results is not None
    maya, raj = result.seat_results
    assert maya.exception_info is None
    assert raj.exception_info == error.model_copy(update={"policy_override": override})
    assert result.verifier_result is not None
    assert result.reward_valid is (override is not None)


async def test_verifier_is_stopped_when_staging_the_seats_fails(tmp_path: Path, envs):
    task_dir = _task_dir(tmp_path)
    source_dir = _source_trial(tmp_path, task_dir)
    envs.verifier.upload_dir = AsyncMock(side_effect=RuntimeError("upload refused"))
    trial = await _regrade_trial(source_dir, task_dir, tmp_path)
    trial.paths.reward_text_path.write_text("1")

    result = await trial.run()

    assert result.exception_info is not None
    assert result.exception_info.exception_message == "upload refused"
    assert result.verifier_result is None
    envs.verifier.exec.assert_not_awaited()
    envs.verifier.stop.assert_awaited_once()


async def test_missing_declared_artifacts_are_refused(tmp_path: Path, envs):
    task_dir = _task_dir(
        tmp_path,
        artifacts=(
            'artifacts = ["/app/board.json", '
            '{ source = "/var/log/raj.log", service = "raj" }]\n'
        ),
    )
    source_dir = _source_trial(tmp_path, task_dir)
    trial = await _regrade_trial(source_dir, task_dir, tmp_path)

    await _assert_refused(
        trial,
        envs,
        source_dir,
        r"/app/board\.json: never collected.*/var/log/raj\.log: never collected",
    )


def _link_seat_log_outside(source_dir: Path) -> None:
    (source_dir / "seats/maya/agent/leak.txt").symlink_to("../../../../host.txt")


def _link_seat_dir_outside(source_dir: Path) -> None:
    shutil.rmtree(source_dir / "seats/maya")
    (source_dir / "seats/maya").symlink_to(source_dir.parent / "host-dir")


def _link_seats_dir_outside(source_dir: Path) -> None:
    shutil.rmtree(source_dir / "seats")
    (source_dir / "seats").symlink_to(source_dir.parent / "host-seats")


def _link_artifact_outside(source_dir: Path) -> None:
    (source_dir / "artifacts/logs/artifacts/leak.txt").symlink_to(
        source_dir.parent / "host.txt"
    )


def _name_seat_outside(source_dir: Path) -> None:
    def rename(result: TrialResult) -> None:
        assert result.seat_results is not None
        result.seat_results[0].seat = "../../host-dir"

    _rewrite_result(source_dir, rename)


@pytest.mark.parametrize(
    ("tamper", "match"),
    [
        (_link_seat_log_outside, "Recorded output links must stay within"),
        (_link_seat_dir_outside, r"no recorded seats/<seat> directory for \['maya'\]"),
        (_link_seats_dir_outside, "has no seats/ directory"),
        (_link_artifact_outside, "Recorded output links must stay within"),
        (_name_seat_outside, "Seat mismatch"),
    ],
)
async def test_links_and_names_leaving_the_record_are_refused(
    tmp_path: Path, envs, tamper, match: str
):
    (tmp_path / "host.txt").write_bytes(HOST_ONLY)
    for host_dir in ("host-dir", "host-seats/maya", "host-seats/raj"):
        (tmp_path / host_dir / "agent").mkdir(parents=True)
        (tmp_path / host_dir / "agent" / "log.txt").write_bytes(HOST_ONLY)
    task_dir = _task_dir(tmp_path)
    source_dir = _source_trial(tmp_path, task_dir)
    tamper(source_dir)
    trial = await _regrade_trial(source_dir, task_dir, tmp_path)

    await _assert_refused(trial, envs, source_dir, match)


@pytest.mark.parametrize(
    ("task", "match"),
    [
        ({"verifier": ""}, "shared-mode verifier"),
        ({"agents": ""}, r"declares no \[agents\.<service>\] seats"),
        (
            {"verifier": 'environment_mode = "separate"\n', "verifier_image": False},
            "starts the seat services",
        ),
    ],
)
async def test_tasks_that_cannot_grade_a_seat_record_are_refused(
    tmp_path: Path, envs, task: dict[str, Any], match: str
):
    task_dir = _task_dir(tmp_path, **task)
    source_dir = _source_trial(tmp_path, task_dir)
    trial = await _regrade_trial(source_dir, task_dir, tmp_path)

    assert type(trial) is SeatsRegradeTrial
    await _assert_refused(trial, envs, source_dir, match)


async def test_single_agent_record_is_refused_for_a_seat_task(tmp_path: Path, envs):
    task_dir = _task_dir(tmp_path)
    source_dir = _source_trial(tmp_path, task_dir)
    shutil.rmtree(source_dir / "seats")
    _rewrite_result(source_dir, lambda result: setattr(result, "seat_results", None))
    trial = await _regrade_trial(source_dir, task_dir, tmp_path)

    assert type(trial) is SeatsRegradeTrial
    await _assert_refused(trial, envs, source_dir, "has no seat_results")


def test_dispatch_keeps_single_and_multi_step_regrades(tmp_path: Path):
    seat_task = Task(_task_dir(tmp_path / "seat"))
    plain_task = Task(_task_dir(tmp_path / "plain", agents=""))
    steps_dir = _task_dir(tmp_path / "steps", agents='[[steps]]\nname = "build"\n')
    (steps_dir / "steps" / "build").mkdir(parents=True)
    (steps_dir / "steps" / "build" / "instruction.md").write_text("Build.\n")
    steps_task = Task(steps_dir)

    seat_source = _source_trial(tmp_path / "seat", seat_task.task_dir)
    logs_only = _source_trial(tmp_path / "logs-only", seat_task.task_dir)
    (logs_only / "result.json").unlink()
    result_only = _source_trial(tmp_path / "result-only", seat_task.task_dir)
    shutil.rmtree(result_only / "seats")
    plain_source = _source_trial(tmp_path / "plain", plain_task.task_dir)
    shutil.rmtree(plain_source / "seats")
    _rewrite_result(plain_source, lambda result: setattr(result, "seat_results", None))

    assert is_seats_source_trial(seat_source)
    assert is_seats_source_trial(logs_only)
    assert is_seats_source_trial(result_only)
    assert not is_seats_source_trial(plain_source)
    assert not is_seats_source_trial(tmp_path / "missing")
    assert regrade_trial_class(plain_task, plain_source) is RegradeTrial
    assert regrade_trial_class(steps_task, plain_source) is MultiStepRegradeTrial
    assert regrade_trial_class(seat_task, plain_source) is SeatsRegradeTrial
    assert regrade_trial_class(plain_task, seat_source) is SeatsRegradeTrial


@pytest.mark.parametrize(
    ("recorded", "optional", "leftover", "error"),
    [
        (("maya",), {"raj"}, None, None),
        (("maya",), set(), None, "Seat mismatch"),
        ((), {"maya", "raj"}, None, "Seat mismatch"),
        (("maya", "maya"), {"raj"}, None, "Seat mismatch"),
        (("maya",), {"raj"}, "raj", "unrecorded seat directories.*raj"),
        (("maya", "raj"), set(), "former", "unrecorded seat directories.*former"),
    ],
)
async def test_regrade_uses_the_recorded_roster(
    tmp_path: Path,
    envs,
    recorded: tuple[str, ...],
    optional: set[str],
    leftover: str | None,
    error: str | None,
):
    task = _task_dir(tmp_path)
    source = _source_trial(tmp_path, task)
    result = TrialResult.model_validate_json((source / "result.json").read_text())
    seats = {seat.seat: seat for seat in result.seat_results or []}
    result.seat_results = [seats[name] for name in recorded]
    result.config.participants = [p for p in _participants() if p.seat in recorded]
    (source / "result.json").write_text(result.model_dump_json())
    (source / "config.json").write_text(
        result.config.model_dump_json(exclude={"agent"})
    )
    for name in seats.keys() - set(recorded):
        shutil.rmtree(source / "seats" / name)
    if leftover:
        extra = source / "seats" / leftover / "agent"
        extra.mkdir(parents=True)
        (extra / "log.txt").write_text("Another run")
    (source / "seats" / "metadata.json").write_text("{}")
    trial = await create_regrade_trial(
        TrialConfig(
            task=TaskConfig(path=task),
            trials_dir=tmp_path / "regraded",
            participants=result.config.participants,
            source_trial=SourceTrialConfig(action="regrade", type="local", path=source),
        )
    )
    for name in optional:
        seat = trial.task.config.agents[name]
        trial.task.config.agents[name] = seat.model_copy(update={"optional": True})

    if error:
        await _assert_refused(trial, envs, source, error)
        return

    trial.paths.reward_json_path.write_text('{"maya": 1}')
    replay = await trial.run()

    assert replay.exception_info is None
    assert [seat.seat for seat in replay.seat_results or []] == list(recorded)
    assert _tree(trial.paths.trial_dir / "seats") == _tree(source / "seats")
    envs.agent.start.assert_not_awaited()
    envs.verifier.start.assert_awaited_once()


async def test_explicit_participants_cannot_omit_a_recorded_seat(tmp_path: Path, envs):
    task = _task_dir(tmp_path)
    source = _source_trial(tmp_path, task)
    trial = await create_regrade_trial(
        TrialConfig(
            task=TaskConfig(path=task),
            trials_dir=tmp_path / "regraded",
            participants=_participants()[:1],
            source_trial=SourceTrialConfig(action="regrade", type="local", path=source),
        )
    )
    await _assert_refused(trial, envs, source, "Participants do not match")
