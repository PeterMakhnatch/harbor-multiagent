"""Unit tests for the pass@k metric utility (``harbor.utils.pass_at_k``).

``pass@k`` is a user-facing metric: it is computed in ``harbor.job`` via
``compute_pass_at_k_by_evals``, stored on ``JobStats`` and rendered by the
``harbor jobs`` CLI. These tests pin the math against an independent reference
implementation and cover the grouping/guard behavior of the public API.
"""

import math
from datetime import datetime, timezone
from pathlib import Path

import pytest

from harbor.models.job.result import JobStats
from harbor.models.task.id import LocalTaskId
from harbor.models.trial.config import TrialConfig
from harbor.models.trial.result import (
    AgentInfo,
    ExceptionInfo,
    ModelInfo,
    SeatResult,
    TrialResult,
)
from harbor.models.verifier.result import VerifierResult
from harbor.utils.pass_at_k import (
    RosterReliability,
    _eligible_k_values,
    _pass_at_k_for_task,
    _pass_pow_k_for_task,
    compute_pass_at_k_by_evals,
    compute_pass_pow_k_by_evals,
    compute_reliability_by_roster,
    format_roster_evals_key,
)


def _reference_pass_at_k(n: int, c: int, k: int) -> float:
    """Independent closed-form reference: ``1 - C(n - c, k) / C(n, k)``.

    This is the Chen et al. 2021 unbiased estimator, computed via exact integer
    binomial coefficients so it is an independent check on the iterative product
    used by the implementation under test.
    """
    if n - c < k:
        return 1.0
    return 1.0 - math.comb(n - c, k) / math.comb(n, k)


# --------------------------------------------------------------------------- #
# _pass_at_k_for_task: the numeric core
# --------------------------------------------------------------------------- #


@pytest.mark.unit
@pytest.mark.parametrize("n", range(1, 13))
def test_pass_at_k_matches_reference_over_grid(n: int) -> None:
    for c in range(n + 1):
        for k in range(1, n + 1):
            assert _pass_at_k_for_task(n, c, k) == pytest.approx(
                _reference_pass_at_k(n, c, k)
            ), f"mismatch at n={n}, c={c}, k={k}"


@pytest.mark.unit
@pytest.mark.parametrize("n", range(1, 13))
def test_pass_pow_k_matches_reference_and_is_bounded_by_pass_at_k(n: int) -> None:
    for c in range(n + 1):
        for k in range(1, n + 1):
            pass_pow_k = _pass_pow_k_for_task(n, c, k)
            assert pass_pow_k == pytest.approx(math.comb(c, k) / math.comb(n, k))
            assert 0 <= pass_pow_k <= _pass_at_k_for_task(n, c, k) + 1e-12


@pytest.mark.unit
@pytest.mark.parametrize("c", [0, 2, 4])
@pytest.mark.parametrize("k", [-1, 0, 5])
def test_pass_pow_k_rejects_invalid_k(c: int, k: int) -> None:
    with pytest.raises(ValueError):
        _pass_pow_k_for_task(n=4, c=c, k=k)


@pytest.mark.unit
def test_pass_at_k_never_solved_is_zero() -> None:
    # c == 0 means no correct samples: pass@k must be 0 for every k <= n.
    assert _pass_at_k_for_task(n=10, c=0, k=1) == pytest.approx(0.0)
    assert _pass_at_k_for_task(n=10, c=0, k=5) == pytest.approx(0.0)


@pytest.mark.unit
def test_pass_at_k_always_solved_is_one() -> None:
    # c == n means every sample is correct: pass@k must be 1 for every k.
    assert _pass_at_k_for_task(n=8, c=8, k=1) == pytest.approx(1.0)
    assert _pass_at_k_for_task(n=8, c=8, k=8) == pytest.approx(1.0)


@pytest.mark.unit
def test_pass_at_k_returns_one_when_failures_below_k() -> None:
    # n - c < k (more samples drawn than failures) guarantees a hit.
    assert _pass_at_k_for_task(n=5, c=4, k=2) == 1.0
    assert _pass_at_k_for_task(n=5, c=3, k=3) == 1.0


@pytest.mark.unit
def test_pass_at_k_known_value() -> None:
    # n=5, c=2, k=2: 1 - C(3, 2)/C(5, 2) = 1 - 3/10 = 0.7
    assert _pass_at_k_for_task(n=5, c=2, k=2) == pytest.approx(0.7)


# --------------------------------------------------------------------------- #
# _eligible_k_values
# --------------------------------------------------------------------------- #


@pytest.mark.unit
@pytest.mark.parametrize("max_k", [0, 1, -3])
def test_eligible_k_values_empty_below_two(max_k: int) -> None:
    assert _eligible_k_values(max_k) == []


@pytest.mark.unit
def test_eligible_k_values_powers_of_two_and_multiples_of_five() -> None:
    # Powers of two (2, 4, 8, 16) union multiples of five (5, 10, 15, 20),
    # deduplicated and sorted.
    assert _eligible_k_values(20) == [2, 4, 5, 8, 10, 15, 16, 20]


@pytest.mark.unit
def test_eligible_k_values_is_sorted_and_deduplicated() -> None:
    values = _eligible_k_values(40)
    assert values == sorted(values)
    assert len(values) == len(set(values))
    assert all(v <= 40 for v in values)
    # 20 appears as both a power-of-two stride target and a multiple of five
    # only once.
    assert values.count(20) == 1


# --------------------------------------------------------------------------- #
# compute_pass_at_k_by_evals: public API over real TrialResult models
# --------------------------------------------------------------------------- #

_FINISHED_AT = datetime(2026, 6, 22, 12, 0, tzinfo=timezone.utc)


def _trial(
    *,
    task_name: str,
    reward: float | int | dict[str, float | int] | None,
    agent_name: str = "claude-code",
    model_name: str | None = "claude-opus-4-8",
    source: str | None = "test-dataset",
    has_verifier: bool = True,
    seat_results: list[SeatResult] | None = None,
) -> TrialResult:
    """Build a minimal ``TrialResult`` exercising ``compute_pass_at_k_by_evals``.

    ``reward`` is wrapped into a single-key ``{"reward": ...}`` dict unless it is
    already a dict (used to test the multi-key guard). ``has_verifier=False``
    models a trial with no verifier result at all.
    """
    if not has_verifier:
        verifier_result = None
    elif isinstance(reward, dict):
        verifier_result = VerifierResult(rewards=reward)
    elif reward is None:
        verifier_result = VerifierResult(rewards=None)
    else:
        verifier_result = VerifierResult(rewards={"reward": reward})

    config = TrialConfig.model_validate(
        {
            "task": {"name": task_name, "source": source},
            "trial_name": f"{task_name}__trial",
            "agent": {"name": agent_name, "model_name": model_name},
        }
    )

    return TrialResult(
        task_name=task_name,
        trial_name=f"{task_name}__trial",
        trial_uri=f"file:///tmp/{task_name}",
        task_id=LocalTaskId(path=Path(f"/tmp/{task_name}")),
        source=source,
        task_checksum="checksum",
        config=config,
        agent_info=AgentInfo(
            name=agent_name,
            version="0.0.0",
            model_info=(
                ModelInfo(name=model_name, provider="anthropic") if model_name else None
            ),
        ),
        verifier_result=verifier_result,
        seat_results=seat_results,
        started_at=_FINISHED_AT,
        finished_at=_FINISHED_AT,
    )


@pytest.mark.unit
def test_compute_pass_at_k_single_task_all_passing() -> None:
    trials = [_trial(task_name="t1", reward=1) for _ in range(4)]

    result = compute_pass_at_k_by_evals(trials)

    assert len(result) == 1
    (pass_at_k,) = result.values()
    # 4 attempts -> eligible k values {2, 4}; all passing -> 1.0 everywhere.
    assert pass_at_k == {2: pytest.approx(1.0), 4: pytest.approx(1.0)}


@pytest.mark.unit
def test_compute_pass_at_k_averages_across_tasks() -> None:
    # Task A solved 1/4, task B solved 4/4. pass@2 = mean of per-task pass@2.
    trials = [_trial(task_name="A", reward=1)] + [
        _trial(task_name="A", reward=0) for _ in range(3)
    ]
    trials += [_trial(task_name="B", reward=1) for _ in range(4)]

    (pass_at_k,) = compute_pass_at_k_by_evals(trials).values()

    expected_pass_2 = (_pass_at_k_for_task(4, 1, 2) + _pass_at_k_for_task(4, 4, 2)) / 2
    assert pass_at_k[2] == pytest.approx(expected_pass_2)


@pytest.mark.unit
def test_compute_pass_at_k_groups_by_eval_key() -> None:
    trials = [
        _trial(task_name="t1", reward=1, agent_name="claude-code") for _ in range(2)
    ]
    trials += [_trial(task_name="t1", reward=1, agent_name="codex") for _ in range(2)]

    result = compute_pass_at_k_by_evals(trials)

    # Two distinct agents -> two separate eval-key entries.
    assert len(result) == 2


@pytest.mark.unit
def test_compute_pass_at_k_missing_verifier_is_excluded() -> None:
    trials = [
        _trial(task_name="t1", reward=None, has_verifier=False),
        _trial(task_name="t1", reward=1),
    ]

    # Only one valid attempt remains, so pass@2 cannot be estimated.
    assert compute_pass_at_k_by_evals(trials) == {}
    assert compute_pass_pow_k_by_evals(trials) == {}
    assert compute_reliability_by_roster(trials) == {}


@pytest.mark.unit
def test_compute_pass_at_k_empty_input() -> None:
    assert compute_pass_at_k_by_evals([]) == {}
    assert compute_pass_pow_k_by_evals([]) == {}
    assert compute_reliability_by_roster([]) == {}


@pytest.mark.unit
def test_compute_pass_at_k_single_attempt_has_no_eligible_k() -> None:
    # Only one trial per task -> min_trials_per_task = 1 -> no eligible k.
    trials = [_trial(task_name="t1", reward=1)]

    assert compute_pass_at_k_by_evals(trials) == {}
    assert compute_pass_pow_k_by_evals(trials) == {}
    assert compute_reliability_by_roster(trials) == {}


@pytest.mark.unit
def test_compute_pass_at_k_non_binary_reward_is_skipped() -> None:
    # A fractional reward is not a binary success signal -> abandon pass@k.
    trials = [_trial(task_name="t1", reward=0.5) for _ in range(2)]

    assert compute_pass_at_k_by_evals(trials) == {}
    assert compute_pass_pow_k_by_evals(trials) == {}
    assert compute_reliability_by_roster(trials) == {}


@pytest.mark.unit
def test_compute_pass_at_k_out_of_range_reward_is_skipped() -> None:
    trials = [_trial(task_name="t1", reward=2) for _ in range(2)]

    assert compute_pass_at_k_by_evals(trials) == {}
    assert compute_pass_pow_k_by_evals(trials) == {}
    assert compute_reliability_by_roster(trials) == {}


@pytest.mark.unit
def test_compute_pass_at_k_multi_key_reward_is_skipped() -> None:
    # Multi-key reward dicts are not single binary pass/fail signals.
    trials = [
        _trial(task_name="t1", reward={"correctness": 1, "style": 1}) for _ in range(2)
    ]

    assert compute_pass_at_k_by_evals(trials) == {}
    assert compute_pass_pow_k_by_evals(trials) == {}
    assert compute_reliability_by_roster(trials) == {}


@pytest.mark.unit
@pytest.mark.parametrize("reward", [True, False])
def test_boolean_reward_invalidates_only_its_eval_group(reward: bool) -> None:
    invalid = _trial(task_name="t1", reward=1)
    assert invalid.verifier_result is not None
    assert invalid.verifier_result.rewards is not None
    invalid.verifier_result.rewards["reward"] = reward
    assert invalid.verifier_result.rewards["reward"] is reward
    assert invalid.reward_valid

    trials = [_trial(task_name="t1", reward=1) for _ in range(2)] + [invalid]
    trials += [_trial(task_name="t1", reward=1, agent_name="codex") for _ in range(2)]
    key = JobStats.format_agent_evals_key("codex", "claude-opus-4-8", "test-dataset")
    expected = {key: {2: 1.0}}
    assert compute_pass_at_k_by_evals(trials) == expected
    assert compute_pass_pow_k_by_evals(trials) == expected
    assert compute_reliability_by_roster(trials) == {
        key: RosterReliability(key, {2: 1.0}, {2: 1.0}, 1, 2)
    }


@pytest.mark.unit
def test_reliability_averages_tasks_and_counts_only_valid_trials() -> None:
    trials = [_trial(task_name="A", reward=r) for r in (1, 1, 0, 0, 0)]
    trials += [_trial(task_name="B", reward=r) for r in (1, 1, 1, 1, 1, 1, 0, 0)]
    excluded = _trial(task_name="A", reward=0.5)
    excluded.exception_info = ExceptionInfo(
        exception_type="ApiRateLimitError",
        exception_message="rate limited",
        exception_traceback="",
        occurred_at=_FINISHED_AT,
    )
    assert not excluded.reward_valid
    trials += [
        excluded,
        _trial(task_name="A", reward=None),
        _trial(task_name="C", reward=None, has_verifier=False),
    ]
    key = JobStats.format_agent_evals_key(
        "claude-code", "claude-opus-4-8", "test-dataset"
    )
    expected_at = {}
    expected_pow = {}
    for k in (2, 4, 5):
        expected_at[k] = (
            _reference_pass_at_k(5, 2, k) + _reference_pass_at_k(8, 6, k)
        ) / 2
        expected_pow[k] = (
            math.comb(2, k) / math.comb(5, k) + math.comb(6, k) / math.comb(8, k)
        ) / 2

    assert compute_pass_at_k_by_evals(trials) == {key: pytest.approx(expected_at)}
    assert compute_pass_pow_k_by_evals(trials) == {key: pytest.approx(expected_pow)}
    results = compute_reliability_by_roster(trials)
    assert set(results) == {key}
    reliability = results[key]
    assert reliability.eval_key == key
    assert reliability.n_tasks == 2
    assert reliability.min_trials_per_task == 5
    assert reliability.pass_at_k == pytest.approx(expected_at)
    assert reliability.pass_pow_k == pytest.approx(expected_pow)
    for k in (2, 4, 5):
        assert 0 <= reliability.pass_pow_k[k] <= reliability.pass_at_k[k] <= 1


@pytest.mark.unit
@pytest.mark.parametrize("seat_results", [None, []])
@pytest.mark.parametrize("model_name", [None, "claude-opus-4-8"])
@pytest.mark.parametrize("source", [None, "test-dataset"])
def test_roster_key_uses_legacy_format_without_seats(
    seat_results: list[SeatResult] | None,
    model_name: str | None,
    source: str | None,
) -> None:
    trials = [
        _trial(
            task_name="t1",
            reward=1,
            model_name=model_name,
            source=source,
            seat_results=seat_results,
        )
        for _ in range(2)
    ]
    key = JobStats.format_agent_evals_key("claude-code", model_name, source or "adhoc")
    assert format_roster_evals_key(trials[0]) == key
    assert compute_pass_at_k_by_evals(trials) == {key: {2: 1.0}}
    assert compute_pass_pow_k_by_evals(trials) == {key: {2: 1.0}}
    assert compute_reliability_by_roster(trials) == {
        key: RosterReliability(key, {2: 1.0}, {2: 1.0}, 1, 2)
    }


@pytest.mark.unit
def test_roster_key_handles_missing_seat_agent_model_and_source() -> None:
    trials = [
        _trial(
            task_name="t1",
            reward=1,
            source=None,
            seat_results=[
                SeatResult(seat="worker", under_test=False),
                SeatResult(
                    seat="lead",
                    under_test=True,
                    agent_info=AgentInfo(name="oracle", version="0.0.0"),
                ),
            ],
        )
        for _ in range(2)
    ]
    key = "lead=oracle@-,worker=unknown@-@adhoc"
    assert format_roster_evals_key(trials[0]) == key
    assert compute_reliability_by_roster(trials) == {
        key: RosterReliability(key, {2: 1.0}, {2: 1.0}, 1, 2)
    }


@pytest.mark.unit
def test_roster_separates_teammates_while_legacy_eval_key_combines_them() -> None:
    trials = []
    expected = {}
    for teammate, model, rewards in (
        ("codex", "gpt-5", (1, 1)),
        ("codex", "gpt-4", (0, 0)),
        ("other-agent", "gpt-5", (0, 1)),
    ):
        key = f"lead=claude-code@claude-opus-4-8,worker={teammate}@{model}@test-dataset"
        for i, reward in enumerate(rewards):
            trial = _trial(task_name="t1", reward=reward)
            seats = [
                SeatResult(seat="lead", under_test=True, agent_info=trial.agent_info),
                SeatResult(
                    seat="worker",
                    under_test=False,
                    agent_info=AgentInfo(
                        name=teammate, version="0.0.0", model_info=ModelInfo(name=model)
                    ),
                ),
            ]
            trial.seat_results = seats if i == 0 else list(reversed(seats))
            assert format_roster_evals_key(trial) == key
            trials.append(trial)
        expected[key] = RosterReliability(
            key,
            {2: float(any(rewards))},
            {2: float(all(rewards))},
            1,
            2,
        )

    assert compute_reliability_by_roster(trials) == expected
    legacy_key = JobStats.format_agent_evals_key(
        "claude-code", "claude-opus-4-8", "test-dataset"
    )
    expected_at = {k: _reference_pass_at_k(6, 3, k) for k in (2, 4, 5)}
    expected_pow = {k: math.comb(3, k) / math.comb(6, k) for k in (2, 4, 5)}
    assert compute_pass_at_k_by_evals(trials) == {
        legacy_key: pytest.approx(expected_at)
    }
    assert compute_pass_pow_k_by_evals(trials) == {
        legacy_key: pytest.approx(expected_pow)
    }
