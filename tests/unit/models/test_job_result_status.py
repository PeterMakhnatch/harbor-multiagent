from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

import pytest

from harbor.models.agent.context import AgentContext
from harbor.models.job.result import JobResult, JobStats
from harbor.models.trial.config import TaskConfig, TrialConfig
from harbor.models.trial.result import AgentInfo, ExceptionInfo, SeatResult, TrialResult
from harbor.models.verifier.result import VerifierResult


def _trial_result(
    name: str,
    *,
    exception_type: str | None = None,
    rewards: dict[str, float | int] | None = None,
) -> TrialResult:
    config = TrialConfig(
        task=TaskConfig(path=Path(f"/tmp/{name}")),
        trial_name=name,
        job_id=uuid4(),
    )
    exception_info = None
    if exception_type is not None:
        exception_info = ExceptionInfo(
            exception_type=exception_type,
            exception_message="failed",
            exception_traceback="traceback",
            occurred_at=datetime(2026, 4, 28, tzinfo=timezone.utc),
        )
    return TrialResult(
        task_name=name,
        trial_name=name,
        trial_uri=f"file:///tmp/{name}",
        task_id=config.task.get_task_id(),
        task_checksum="abc123",
        config=config,
        agent_info=AgentInfo(name="test-agent", version="1.0"),
        verifier_result=VerifierResult(rewards=rewards)
        if rewards is not None
        else None,
        exception_info=exception_info,
    )


@pytest.mark.unit
def test_job_result_derives_progress_stats_for_legacy_payload() -> None:
    started_at = datetime(2026, 4, 28, 9, 0, tzinfo=timezone.utc)
    payload = {
        "id": str(uuid4()),
        "started_at": started_at.isoformat(),
        "finished_at": None,
        "n_total_trials": 3,
        "stats": {"n_trials": 1, "n_errors": 1, "evals": {}},
    }

    result = JobResult.model_validate(payload)

    assert result.stats.n_completed_trials == 1
    assert result.stats.n_errored_trials == 1
    assert result.stats.n_running_trials == 0
    assert result.stats.n_pending_trials == 2
    assert result.stats.n_cancelled_trials == 0
    assert result.stats.n_retries == 0
    assert result.updated_at == started_at


@pytest.mark.unit
def test_job_result_derives_completed_progress_for_legacy_final_payload() -> None:
    started_at = datetime(2026, 4, 28, 9, 0, tzinfo=timezone.utc)
    finished_at = datetime(2026, 4, 28, 9, 30, tzinfo=timezone.utc)
    payload = {
        "id": str(uuid4()),
        "started_at": started_at.isoformat(),
        "finished_at": finished_at.isoformat(),
        "n_total_trials": 2,
        "stats": {"n_trials": 2, "n_errors": 0, "evals": {}},
    }

    result = JobResult.model_validate(payload)

    assert result.stats.n_pending_trials == 0
    assert result.updated_at == finished_at


@pytest.mark.unit
def test_job_stats_counts_trial_results() -> None:
    trial_results = [
        _trial_result("passed"),
        _trial_result("errored", exception_type="RuntimeError"),
        _trial_result("cancelled", exception_type="CancelledError"),
    ]

    stats = JobStats.from_trial_results(
        trial_results,
        n_total_trials=5,
        n_running_trials=1,
        n_retries=2,
    )

    assert stats.n_completed_trials == 3
    assert stats.n_running_trials == 1
    assert stats.n_pending_trials == 1
    assert stats.n_errored_trials == 2
    assert stats.n_cancelled_trials == 1
    assert stats.n_retries == 2


@pytest.mark.unit
def test_job_stats_accepts_legacy_field_names() -> None:
    stats = JobStats.model_validate(
        {
            "n_trials": 2,
            "n_errors": 1,
        }
    )

    assert stats.n_completed_trials == 2
    assert stats.n_running_trials == 0
    assert stats.n_pending_trials == 0
    assert stats.n_errored_trials == 1
    assert stats.n_cancelled_trials == 0
    assert stats.n_retries == 0


@pytest.mark.unit
def test_job_result_serializes_progress_stats() -> None:
    trial_result = _trial_result("passed")
    started_at = datetime(2026, 4, 28, 9, 0, tzinfo=timezone.utc)
    finished_at = datetime(2026, 4, 28, 9, 5, tzinfo=timezone.utc)
    stats = JobStats.from_trial_results([trial_result], n_total_trials=1)

    result = JobResult(
        id=uuid4(),
        started_at=started_at,
        updated_at=finished_at,
        finished_at=finished_at,
        n_total_trials=1,
        stats=stats,
    )

    restored = JobResult.model_validate_json(result.model_dump_json())
    serialized = result.model_dump()

    assert restored.stats == stats
    assert "status" not in serialized
    assert "n_trials" not in serialized["stats"]
    assert "n_errors" not in serialized["stats"]


@pytest.mark.unit
def test_job_stats_updates_after_json_round_trip() -> None:
    started_at = datetime(2026, 4, 28, 9, 0, tzinfo=timezone.utc)
    result = JobResult(
        id=uuid4(),
        started_at=started_at,
        updated_at=started_at,
        finished_at=None,
        n_total_trials=2,
        stats=JobStats.from_trial_results(
            [_trial_result("passed", rewards={"reward": 1})],
            n_total_trials=2,
        ),
    )
    restored = JobResult.model_validate_json(result.model_dump_json())
    cancelled = _trial_result(
        "cancelled",
        exception_type="CancelledError",
        rewards={"reward": 0},
    )

    restored.stats.increment(cancelled)
    restored.stats.remove_trial(cancelled)

    eval_stats = next(iter(restored.stats.evals.values()))
    assert restored.stats.n_completed_trials == 1
    assert restored.stats.n_errored_trials == 0
    assert restored.stats.n_cancelled_trials == 0
    assert eval_stats.exception_stats["CancelledError"] == []
    assert 0 not in eval_stats.reward_stats["reward"]


@pytest.mark.unit
def test_job_result_migrates_legacy_status_into_stats() -> None:
    started_at = datetime(2026, 4, 28, 9, 0, tzinfo=timezone.utc)
    payload = {
        "id": str(uuid4()),
        "started_at": started_at.isoformat(),
        "updated_at": started_at.isoformat(),
        "finished_at": None,
        "n_total_trials": 4,
        "stats": {"n_trials": 2, "n_errors": 1, "evals": {}},
        "status": {
            "n_completed_trials": 2,
            "n_running_trials": 1,
            "n_pending_trials": 1,
            "n_errored_trials": 1,
            "n_cancelled_trials": 0,
            "n_retries": 1,
        },
    }

    result = JobResult.model_validate(payload)

    assert result.stats.n_completed_trials == 2
    assert result.stats.n_errored_trials == 1
    assert result.stats.n_running_trials == 1
    assert result.stats.n_pending_trials == 1
    assert result.stats.n_cancelled_trials == 0
    assert result.stats.n_retries == 1


def _seat(seat: str, agent: str = "seat-agent") -> SeatResult:
    return SeatResult(
        seat=seat, under_test=True, agent_info=AgentInfo(name=agent, version="1")
    )


@pytest.mark.unit
def test_job_stats_seat_evals_dedupe_and_remove() -> None:
    result = _trial_result(
        "seated", exception_type="RuntimeError", rewards={"reward": 1}
    )
    result.seat_results = [_seat("a", "agent-a"), _seat("b", "agent-b")]
    stats = JobStats.from_trial_results([result])
    assert stats.n_completed_trials == stats.n_errored_trials == 1
    assert {key: (s.n_trials, s.n_errors) for key, s in stats.evals.items()} == {
        "agent-a__adhoc": (1, 1),
        "agent-b__adhoc": (1, 1),
    }
    assert all(
        (s.reward_stats["reward"], s.exception_stats)
        == ({1: ["seated"]}, {"RuntimeError": ["seated"]})
        for s in stats.evals.values()
    )
    stats.remove_trial(result)
    assert stats.n_completed_trials == stats.n_errored_trials == 0
    assert all(
        (s.n_trials, s.n_errors, s.reward_stats["reward"][1], s.exception_stats)
        == (0, 0, [], {"RuntimeError": []})
        for s in stats.evals.values()
    )
    result.seat_results = [_seat("c"), _seat("d")]
    stats = JobStats.from_trial_results([result])
    assert len(stats.evals) == 1
    assert stats.evals["seat-agent__adhoc"].n_trials == 1


@pytest.mark.unit
def test_job_stats_preserves_unknown_cost_across_retry() -> None:
    unpriced = _trial_result("cost")
    stats = JobStats.from_trial_results([unpriced])
    assert stats.cost_usd is None
    priced = unpriced.model_copy(deep=True)
    priced.agent_result = AgentContext(n_input_tokens=4, cost_usd=2.5)
    stats.update_trial(priced, previous_result=unpriced)
    assert stats.cost_usd == 2.5
    unpriced_again = priced.model_copy(deep=True)
    unpriced_again.agent_result = AgentContext()
    stats.update_trial(unpriced_again, previous_result=priced)
    assert stats.cost_usd is None
