from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

import pytest
from pydantic import ValidationError

from harbor.job_plan import JobPlan
from harbor.models.agent.context import AgentContext
from harbor.models.job.config import JobConfig
from harbor.models.job.lock import TaskLock, TrialLock, VerifierLock
from harbor.models.job.result import JobResult, JobStats
from harbor.models.trial.config import (
    AgentConfig,
    EnvironmentConfig,
    Participant,
    TaskConfig,
    TrialConfig,
)
from harbor.models.trial.result import (
    AgentInfo,
    ExceptionInfo,
    ModelInfo,
    SeatResult,
    TimingInfo,
    TrialResult,
)

ROSTER = [
    {"seat": "maya", "name": "claude-code", "model_name": "anthropic/claude-opus-5"},
    {"seat": "raj", "name": "codex", "model_name": "openai/gpt-5.5"},
]


def _trial_config(**kwargs) -> TrialConfig:
    return TrialConfig(task=TaskConfig(path=Path("task")), **kwargs)


def test_participants_parse_as_agent_configs_with_a_seat():
    config = _trial_config(participants=ROSTER)

    assert [p.seat for p in config.participants] == ["maya", "raj"]
    assert isinstance(config.participants[0], AgentConfig)
    assert config.participants[1].model_name == "openai/gpt-5.5"


def test_participant_needs_a_seat():
    with pytest.raises(ValidationError, match="seat"):
        _trial_config(participants=[{"name": "nop"}])


@pytest.mark.parametrize("model", [TrialConfig, JobConfig])
def test_two_participants_for_one_seat_are_refused(model):
    roster = [{"seat": "maya", "name": "nop"}, {"seat": "maya", "name": "oracle"}]
    kwargs = {"task": TaskConfig(path=Path("task"))} if model is TrialConfig else {}

    with pytest.raises(ValidationError, match=r"Seats \['maya'\] have more than one"):
        model(participants=roster, **kwargs)


@pytest.mark.parametrize(
    "field, value",
    [
        ("override_timeout_sec", 10),
        ("max_timeout_sec", 10),
        ("n_concurrent", 2),
        ("concurrency_group", "pool"),
        ("skills", ["./skills"]),
        ("load_trajectory", "t.json"),
        ("extra_allowed_hosts", ["example.com"]),
    ],
)
def test_per_agent_run_settings_are_refused_on_a_participant(field, value):
    with pytest.raises(ValidationError, match=f"sets {field}"):
        Participant(seat="maya", name="nop", **{field: value})


def test_empty_participants_leave_dumps_unchanged():
    config = _trial_config()

    assert "participants" not in config.model_dump(exclude_none=True)
    assert "participants" not in config.model_dump_json()


def test_trial_config_round_trips_participants():
    config = _trial_config(participants=ROSTER)

    again = TrialConfig.model_validate_json(config.model_dump_json())

    assert again.participants == config.participants


def test_job_plan_passes_participants_to_every_trial():
    job = JobConfig(participants=ROSTER)

    trials = JobPlan.build_trial_configs(
        job,
        [TaskConfig(path=Path("a")), TaskConfig(path=Path("b"))],
        job_id=uuid4(),
    )

    assert [len(trial.participants) for trial in trials] == [2, 2]
    assert trials[0].participants[0].seat == "maya"


def _lock(participants) -> TrialLock:
    return TrialLock(
        task=TaskLock(name="task", type="local", digest=f"sha256:{'a' * 64}"),
        agent=AgentConfig(),
        participants=participants,
        environment=EnvironmentConfig(),
        verifier=VerifierLock(),
    )


def test_trial_lock_tells_rosters_apart():
    roster = [Participant.model_validate(p) for p in ROSTER]
    swapped = [roster[0].model_copy(update={"model_name": "openai/gpt-6-luna"})]

    assert _lock(roster) == _lock([p.model_copy() for p in roster])
    assert _lock(roster) == _lock(list(reversed(roster)))
    assert _lock(roster) != _lock(swapped + roster[1:])
    assert "participants" not in _lock([]).model_dump_json()


def _result(**kwargs) -> TrialResult:
    config = _trial_config()
    return TrialResult(
        task_name="task",
        trial_name=config.trial_name,
        trial_uri="file:///tmp/trial",
        task_id=config.task.get_task_id(),
        task_checksum="abc",
        config=config,
        agent_info=AgentInfo(name="claude-code", version="1"),
        **kwargs,
    )


def _seat(seat: str, under_test: bool, cost: float | None, **kwargs) -> SeatResult:
    return SeatResult(
        seat=seat,
        under_test=under_test,
        agent_info=AgentInfo(name="pi", version="1"),
        agent_result=AgentContext(n_input_tokens=10, n_output_tokens=2, cost_usd=cost),
        agent_setup=TimingInfo(started_at=datetime.now(timezone.utc)),
        agent_execution=TimingInfo(started_at=datetime.now(timezone.utc)),
        **kwargs,
    )


def test_seat_results_round_trip_through_result_json():
    result = _result(seat_results=[_seat("maya", True, 0.5), _seat("raj", False, 0.25)])

    again = TrialResult.model_validate_json(result.model_dump_json(indent=4))

    assert again.seat_results == result.seat_results
    assert [(s.seat, s.under_test) for s in again.seat_results or []] == [
        ("maya", True),
        ("raj", False),
    ]


def test_result_without_seats_has_no_seat_results_key():
    assert "seat_results" not in _result().model_dump_json()


def test_token_and_cost_totals_sum_every_seat():
    result = _result(seat_results=[_seat("maya", True, 0.5), _seat("raj", False, 0.25)])

    assert result.compute_token_cost_totals() == (20, None, 4, 0.75)


def test_cost_is_unknown_when_a_seat_that_ran_a_model_has_none():
    priced = _seat("maya", True, 0.5)
    unpriced = _seat("raj", False, None)
    unpriced.agent_info = AgentInfo(
        name="pi", version="1", model_info=ModelInfo(name="m", provider="p")
    )
    oracle = _seat("lee", False, None)

    unknown = _result(seat_results=[priced, unpriced])
    no_model = _result(seat_results=[priced, oracle])

    assert unknown.compute_token_cost_totals() == (20, None, 4, None)
    assert no_model.compute_token_cost_totals() == (20, None, 4, 0.5)


def _team_trial(name: str, cost: float, support_cost: float | None) -> TrialResult:
    support = _seat("raj", False, support_cost)
    support.agent_info = AgentInfo(
        name="pi", version="1", model_info=ModelInfo(name="m")
    )
    result = _result(seat_results=[_seat("maya", True, cost), support])
    result.trial_name = name
    return result


@pytest.mark.parametrize("partial_first", [False, True])
def test_job_keeps_known_charges_without_claiming_a_complete_cost(partial_first):
    trials = [_team_trial("one", 0.5, 0.25), _team_trial("two", 1.0, None)]
    if partial_first:
        trials.reverse()

    stats = JobStats.from_trial_results(trials)

    assert stats.cost_usd is None
    assert stats.partial_cost is not None
    assert stats.partial_cost.n_unpriced_trials == 1
    assert stats.partial_cost.known_cost_usd == 1.75
    assert stats.model_dump(mode="json")["partial_cost"]["known_cost_usd"] == 1.75
    assert (stats.n_input_tokens, stats.n_output_tokens) == (40, 8)


def test_job_retries_restore_the_full_cost_only_after_all_seats_report():
    priced = _team_trial("one", 0.5, 0.25)
    missing = _team_trial("two", 1.0, None)
    another = _team_trial("one", 0.5, None)
    stats = JobStats.from_trial_results([priced, missing])
    stats.update_trial(another, priced)
    job = JobResult(
        id=uuid4(),
        started_at=datetime.now(timezone.utc),
        n_total_trials=2,
        stats=stats,
    )
    stats = JobResult.model_validate_json(job.model_dump_json()).stats

    assert stats.cost_usd is None
    assert stats.partial_cost is not None
    assert stats.partial_cost.n_unpriced_trials == 2
    assert stats.partial_cost.known_cost_usd == 1.5

    stats.update_trial(priced, another)
    assert stats.cost_usd is None
    assert stats.partial_cost is not None
    assert stats.partial_cost.known_cost_usd == 1.75

    stats.update_trial(_team_trial("two", 1.0, 0.0), missing)
    assert stats.cost_usd == 1.75
    assert "partial_cost" not in stats.model_dump()
    assert stats.n_completed_trials == 2
    assert stats.n_input_tokens == 40


def test_retry_removing_the_only_unpriced_team_leaves_no_charge():
    priced = _team_trial("one", 0.5, 0.25)
    missing = _team_trial("one", 1.0, None)
    stats = JobStats.from_trial_results([priced])
    stats.update_trial(missing, priced)

    assert stats.cost_usd is None
    assert stats.partial_cost is not None
    assert stats.partial_cost.known_cost_usd == 1.0
    stats.remove_trial(missing)
    assert stats.cost_usd is None
    assert stats.partial_cost is None


def test_removing_an_unpriced_team_does_not_invent_a_price_for_other_trials():
    missing = _team_trial("two", 1.0, None)
    ordinary = _result(agent_result=AgentContext(n_input_tokens=3))
    stats = JobStats.from_trial_results([ordinary, missing])

    stats.remove_trial(missing)
    assert stats.cost_usd is None
    assert "partial_cost" not in stats.model_dump()
    stats.increment(_result(agent_result=AgentContext(cost_usd=0.25)))
    assert stats.cost_usd == 0.25
    assert "partial_cost" not in stats.model_dump()


def test_seat_exceptions_count_as_recorded_exceptions():
    timeout = ExceptionInfo(
        exception_type="AgentTimeoutError",
        exception_message="Agent execution timed out after 1 seconds",
        exception_traceback="",
        occurred_at=datetime.now(timezone.utc),
    )
    result = _result(
        seat_results=[
            _seat("maya", True, 0.5),
            _seat("raj", False, 0.1, exception_info=timeout),
        ]
    )

    assert result.recorded_exceptions() == [timeout]
