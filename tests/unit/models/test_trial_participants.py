from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

import pytest
from pydantic import ValidationError

from harbor.job_plan import JobPlan
from harbor.models.agent.context import AgentContext
from harbor.models.job.config import JobConfig
from harbor.models.job.lock import TaskLock, TrialLock, VerifierLock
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
        ("skills", ["./skills"]),
        ("load_trajectory", "t.json"),
        ("extra_allowed_hosts", ["example.com"]),
    ],
)
def test_per_agent_run_settings_are_refused_on_a_participant(field, value):
    with pytest.raises(ValidationError, match=f"sets {field}"):
        Participant(seat="maya", name="nop", **{field: value})


def test_participants_parse_concurrency_settings():
    config = _trial_config(
        participants=[
            {**ROSTER[0], "n_concurrent": 2, "concurrency_group": "pool"},
            {**ROSTER[1], "n_concurrent": 1},
        ]
    )

    assert [(p.n_concurrent, p.concurrency_group) for p in config.participants] == [
        (2, "pool"),
        (1, None),
    ]


def test_participant_implicit_concurrency_keys_ignore_seat_and_limit():
    identity = {"name": "claude-code", "model_name": "anthropic/claude-opus-5"}
    first = Participant(seat="maya", n_concurrent=2, **identity)
    second = Participant(seat="raj", n_concurrent=3, **identity)

    assert first.concurrency_key == second.concurrency_key
    assert first.concurrency_key == AgentConfig(**identity).concurrency_key
    assert first.concurrency_key != Participant(**ROSTER[1]).concurrency_key


def test_participant_explicit_concurrency_keys_use_the_group():
    first = Participant(**ROSTER[0], n_concurrent=2, concurrency_group="shared")
    second = Participant(**ROSTER[1], n_concurrent=2, concurrency_group="shared")
    other = Participant(**ROSTER[0], n_concurrent=2, concurrency_group="other")

    assert first.concurrency_key == second.concurrency_key
    assert first.concurrency_key != other.concurrency_key
    assert first.concurrency_key != Participant(**ROSTER[0]).concurrency_key


@pytest.mark.parametrize("limit", [2, 3, 4])
def test_job_allows_participant_pool_capacity_within_trial_bounds(limit):
    job = JobConfig(
        n_concurrent_trials=2,
        participants=[
            {**ROSTER[0], "n_concurrent": limit},
            {**ROSTER[0], "seat": "lee", "n_concurrent": limit},
            {**ROSTER[1], "n_concurrent": 1},
        ],
    )

    assert [p.n_concurrent for p in job.participants] == [limit, limit, 1]


@pytest.mark.parametrize("limit", [1, 5])
def test_job_rejects_participant_pool_capacity_outside_trial_bounds(limit):
    with pytest.raises(ValidationError):
        JobConfig(
            n_concurrent_trials=2,
            participants=[
                {**ROSTER[0], "n_concurrent": limit},
                {**ROSTER[0], "seat": "lee", "n_concurrent": limit},
                {**ROSTER[1], "n_concurrent": 1},
            ],
        )


def test_job_rejects_participant_concurrency_group_without_limit():
    with pytest.raises(ValidationError, match="must set n_concurrent"):
        JobConfig(participants=[{**ROSTER[0], "concurrency_group": "shared"}])


@pytest.mark.parametrize("cross_agents", [False, True])
def test_job_rejects_conflicting_participant_concurrency_group_limits(cross_agents):
    first = {"name": "claude-code", "n_concurrent": 2, "concurrency_group": "shared"}
    second = {**ROSTER[1], "n_concurrent": 3, "concurrency_group": "shared"}
    kwargs = (
        {"agents": [AgentConfig(**first)], "participants": [second]}
        if cross_agents
        else {"participants": [{"seat": "maya", **first}, second]}
    )

    with pytest.raises(ValidationError, match="concurrency_group 'shared'"):
        JobConfig(**kwargs)


@pytest.mark.parametrize("cross_agents", [False, True])
@pytest.mark.parametrize("first_limit, second_limit", [(2, 3), (None, 2), (2, None)])
def test_job_rejects_participant_implicit_pool_conflicts_without_env_leak(
    cross_agents, first_limit, second_limit
):
    secret = "secret-123"
    first = {
        "name": "claude-code",
        "model_name": "anthropic/claude-opus-5",
        "n_concurrent": first_limit,
        "env": {"ANTHROPIC_API_KEY": secret},
    }
    second = {"seat": "raj", **first, "n_concurrent": second_limit}
    kwargs = (
        {"agents": [AgentConfig(**first)], "participants": [second]}
        if cross_agents
        else {"participants": [{"seat": "maya", **first}, second]}
    )

    with pytest.raises(ValidationError, match="implicit agent concurrency pool") as exc:
        JobConfig(**kwargs)

    assert secret not in exc.value.errors(include_input=False)[0]["msg"]
    assert secret not in str(exc.value)


def test_job_allows_matching_agent_and_participant_pool_limits():
    participant = Participant(**ROSTER[0], n_concurrent=2)
    agent = AgentConfig(
        name=participant.name, model_name=participant.model_name, n_concurrent=2
    )
    job = JobConfig(n_concurrent_trials=2, agents=[agent], participants=[participant])

    assert job.agents[0].concurrency_key == job.participants[0].concurrency_key
    assert job.agents[0].n_concurrent == job.participants[0].n_concurrent == 2


def test_empty_participants_leave_dumps_unchanged():
    config = _trial_config()

    assert "participants" not in config.model_dump(exclude_none=True)
    assert "participants" not in config.model_dump_json()


def test_trial_config_round_trips_participants():
    config = _trial_config(participants=ROSTER)

    again = TrialConfig.model_validate_json(config.model_dump_json())

    assert again.participants == config.participants


def test_job_plan_passes_participants_to_every_trial():
    job = JobConfig(
        participants=[
            {**p, "n_concurrent": 2, "concurrency_group": "shared"} for p in ROSTER
        ]
    )

    trials = JobPlan.build_trial_configs(
        job,
        [TaskConfig(path=Path("a")), TaskConfig(path=Path("b"))],
        job_id=uuid4(),
    )

    assert [trial.participants for trial in trials] == [job.participants] * 2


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


def _seat(seat: str, under_test: bool, cost: float, **kwargs) -> SeatResult:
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
    unpriced = _seat("raj", False, 0.25)
    unpriced.agent_info = AgentInfo(
        name="pi", version="1", model_info=ModelInfo(name="m", provider="p")
    )
    unpriced.agent_result.cost_usd = None
    oracle = _seat("lee", False, 0.25)
    oracle.agent_result.cost_usd = None

    unknown = _result(seat_results=[priced, unpriced])
    no_model = _result(seat_results=[priced, oracle])

    assert unknown.compute_token_cost_totals() == (20, None, 4, None)
    assert no_model.compute_token_cost_totals() == (20, None, 4, 0.5)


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
