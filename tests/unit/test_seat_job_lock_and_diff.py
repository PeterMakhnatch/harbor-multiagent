from datetime import UTC, datetime
from pathlib import Path

import pytest

from harbor.job_diff import (
    DiffAction,
    SourceTrial,
    compare_job_trials,
    load_source_trials,
)
from harbor.job_plan import JobPlan
from harbor.metrics.mean import Mean
from harbor.models.job.config import JobConfig, SourceJobConfig
from harbor.models.job.lock import TrialLock
from harbor.models.trial.config import (
    Participant,
    TaskConfig,
    TrialConfig,
    VerifierConfig,
)
from harbor.models.trial.paths import TrialPaths
from harbor.models.trial.result import ExceptionInfo, SeatResult, TrialResult
from harbor.models.verifier.result import VerifierResult
from harbor.tasks.client import TaskDownloadResult

ROSTER = [
    {"seat": "maya", "name": "agent-a", "model_name": "model-a"},
    {"seat": "raj", "name": "agent-b", "model_name": "model-b"},
]


def _plan(tmp_path: Path, *, seat_task=True, separate=False, disabled=False) -> JobPlan:
    task_dir = tmp_path / "task"
    task_dir.mkdir()
    toml = (
        '[task]\nname = "example/task"\nversion = "1.2.3"\n[agent]\ntimeout_sec = 600\n'
    )
    if seat_task:
        toml += "[agents.maya]\n[agents.raj]\nunder_test = false\n"
    if separate:
        toml += '[verifier]\nenvironment_mode = "separate"\n'
    (task_dir / "task.toml").write_text(toml)
    task = TaskConfig(path=task_dir)
    config = JobConfig(
        tasks=[task],
        participants=[Participant.model_validate(p) for p in ROSTER]
        if seat_task
        else [],
        verifier=VerifierConfig(disable=disabled),
    )
    return JobPlan.from_resolved(
        config,
        task_configs=[task],
        metrics={"adhoc": [Mean()]},
        task_download_results={
            task.get_task_id(): TaskDownloadResult(
                path=task_dir, download_time_sec=0, cached=True
            )
        },
    )


def _source(tmp_path: Path, target: TrialLock, *, version="1.2.3", lock=None):
    source_lock = lock or target.model_copy(
        update={"task": target.task.model_copy(update={"version": version})}
    )
    task = TaskConfig(path=tmp_path / "task")
    trial_dir = tmp_path / "source-trial"
    result = TrialResult(
        task_name="example/task",
        trial_name="source-trial",
        trial_uri=trial_dir.as_uri(),
        task_id=task.get_task_id(),
        task_checksum="checksum",
        config=TrialConfig(
            task=task,
            participants=source_lock.participants,
            verifier=VerifierConfig(disable=source_lock.verifier.disable),
        ),
        agent_info={"name": "oracle", "version": "1.0"},
        finished_at=datetime.now(UTC),
        verifier_result=VerifierResult(rewards={"reward": 1}),
        seat_results=[
            SeatResult(seat=p.seat, under_test=p.seat == "maya")
            for p in source_lock.participants
        ]
        or None,
    )
    return SourceTrial(
        source_job=SourceJobConfig(
            action="diff", type="local", path=tmp_path / "source-job"
        ),
        trial_dir=trial_dir,
        result=result,
        lock=source_lock,
    )


def _fail_seat(source: SourceTrial, exception_type: str) -> None:
    assert source.result.seat_results is not None
    source.result.seat_results[0].exception_info = ExceptionInfo.from_exception(
        RuntimeError("seat failed")
    ).model_copy(update={"exception_type": exception_type})


def test_trial_lock_validation_and_single_agent_wire_format(tmp_path: Path) -> None:
    lock = _plan(tmp_path).trial_locks[0]
    single_agent = lock.model_copy(update={"participants": []})
    payload = single_agent.model_dump(mode="json")
    assert payload["schema_version"] == 2
    assert "participants" not in payload

    payload = lock.model_dump(mode="json")
    payload["participants"] = [payload["participants"][0]] * 2
    with pytest.raises(ValueError, match=r"Seats \['maya'\] have more than one"):
        TrialLock.model_validate(payload)


@pytest.mark.parametrize(
    ("disabled", "reward", "exception_type", "expected"),
    [
        (False, True, None, DiffAction.REUSE),
        (True, False, "AgentAuthenticationError", DiffAction.RERUN),
        (True, True, "AgentTimeoutError", DiffAction.RERUN),
        (False, True, "AgentTimeoutError", DiffAction.REUSE),
    ],
)
def test_persisted_seats(tmp_path, disabled, reward, exception_type, expected) -> None:
    plan = _plan(tmp_path, disabled=disabled)
    target = plan.trial_locks[0]
    source_lock = target.model_copy(
        update={"participants": list(reversed(target.participants))}
    )
    source = _source(tmp_path, target, lock=source_lock)
    source.result.verifier_result = (
        VerifierResult(rewards={"reward": 1}) if reward else None
    )
    if exception_type is not None:
        _fail_seat(source, exception_type)
    assert source.source_job.path is not None
    job_dir = source.source_job.path
    trial_dir = job_dir / source.trial_name
    trial_dir.mkdir(parents=True)
    (job_dir / "config.json").write_text(plan.config.model_dump_json())
    paths = TrialPaths(trial_dir)
    paths.result_path.write_text(source.result.model_dump_json(indent=4))
    paths.lock_path.write_text(source.lock.model_dump_json(indent=4, exclude_none=True))

    loaded = load_source_trials([(source.source_job, job_dir)])
    assert [p.seat for p in loaded[0].lock.participants] == ["raj", "maya"]
    assert loaded[0].result.seat_results == source.result.seat_results
    diff = compare_job_trials(plan, loaded).trials[0]
    assert diff.action == expected
    if expected == DiffAction.REUSE:
        assert diff.source is loaded[0]
    else:
        assert diff.reason == "source trials failed or are incomplete"


@pytest.mark.parametrize(
    "change", ["model", "agent", "kwargs", "seat_count", "single_target"]
)
def test_multi_seat_mismatch(tmp_path: Path, change: str) -> None:
    plan = _plan(tmp_path, seat_task=change != "single_target")
    target = plan.trial_locks[0]
    participants = [p.model_copy(deep=True) for p in target.participants]
    if change == "single_target":
        participants = [Participant.model_validate(p) for p in ROSTER]
    elif change == "seat_count":
        participants.pop()
    else:
        update = {
            "model": {"model_name": "changed"},
            "agent": {"name": "changed"},
            "kwargs": {"kwargs": {"temperature": 0.9}},
        }[change]
        participants[0] = participants[0].model_copy(update=update)
    source = _source(
        tmp_path, target, lock=target.model_copy(update={"participants": participants})
    )

    diff = compare_job_trials(plan, [source]).trials[0]
    assert diff.action == DiffAction.RERUN
    assert diff.reason == "non-task trial inputs differ"


def test_multi_seat_regrade_downgrade(tmp_path: Path) -> None:
    plan = _plan(tmp_path, separate=True)
    source = _source(tmp_path, plan.trial_locks[0], version="1.1.9")

    diff = compare_job_trials(plan, [source]).trials[0]
    assert diff.action == DiffAction.RERUN
    assert diff.regrade_downgraded
    assert "Regrade does not support seat tasks" in diff.reason
