from types import MappingProxyType
from typing import cast

import pytest

from harbor.metrics.base import MissingPolicy, NumericReward, RewardDict
from harbor.metrics.pace import compute_pace_decomposition

Arm = dict[str, list[RewardDict | NumericReward | None]]


@pytest.mark.parametrize(
    ("missing", "scores", "headcount", "coordination", "total"),
    [
        ("drop", {"solo": 0.5, "indep": 0.75, "team": 0.75}, 0.25, 0.0, 0.25),
        (
            "zero",
            {"solo": 0.375, "indep": 0.625, "team": 2 / 3},
            0.25,
            1 / 24,
            7 / 24,
        ),
    ],
)
def test_pace_macro_averages_tasks_and_keeps_honest_counts(
    missing: MissingPolicy,
    scores: dict[str, float],
    headcount: float,
    coordination: float,
    total: float,
) -> None:
    solo: Arm = {"b": [0, None], "a": [1, 1, 1, None], "solo_only": [1, 1]}
    indep: Arm = {"a": [0, 1], "b": [1, 1, 1, None]}
    team: Arm = {"b": [0, 1, None], "a": [1]}

    result = compute_pace_decomposition(solo, indep, team, missing=missing)

    assert result.metric == "reward"
    assert result.missing == missing
    assert result.shared_tasks == ("a", "b")
    assert result.dropped_tasks == {"solo_only": ("indep", "team")}
    actual_scores = {role: summary.score for role, summary in result.arms.items()}
    assert actual_scores == pytest.approx(scores)
    assert {
        role: (
            summary.role,
            summary.shared_tasks,
            summary.total_trials,
            summary.measured_trials,
            summary.unmeasured_trials,
        )
        for role, summary in result.arms.items()
    } == {
        "solo": ("solo", 2, 6, 4, 2),
        "indep": ("indep", 2, 6, 5, 1),
        "team": ("team", 2, 4, 3, 1),
    }
    assert result.headcount == pytest.approx(headcount)
    assert result.coordination == pytest.approx(coordination)
    assert result.total == pytest.approx(total)
    assert result.guard_effect is None
    assert result.total_with_guard is None


@pytest.mark.parametrize("missing", ["drop", "zero"])
def test_pace_cohort_distinguishes_unmeasured_trials_from_absent_trials(
    missing: MissingPolicy,
) -> None:
    solo: Arm = {
        "z": [1],
        "a": [0],
        "unmeasured": [None, {}],
        "empty": [],
        "solo_only": [1],
    }
    indep: Arm = {
        "a": [1],
        "z": [0],
        "unmeasured": [1],
        "empty": [1],
        "indep_only": [1],
    }
    team: Arm = {
        "z": [1],
        "a": [1],
        "unmeasured": [1],
        "empty": [1],
        "team_only": [1],
    }

    result = compute_pace_decomposition(solo, indep, team, missing=missing)

    dropped = {
        "empty": ("solo",),
        "solo_only": ("indep", "team"),
        "indep_only": ("solo", "team"),
        "team_only": ("solo", "indep"),
    }
    if missing == "drop":
        assert result.shared_tasks == ("a", "z")
        dropped["unmeasured"] = ("solo",)
        assert result.arms["solo"].total_trials == 2
        assert result.arms["solo"].unmeasured_trials == 0
        assert result.arms["solo"].score == 0.5
    else:
        assert result.shared_tasks == ("a", "unmeasured", "z")
        assert result.arms["solo"].total_trials == 4
        assert result.arms["solo"].unmeasured_trials == 2
        assert result.arms["solo"].score == pytest.approx(1 / 3)
    assert result.arms["solo"].measured_trials == 2
    assert result.dropped_tasks == dropped


def test_pace_guard_changes_cohort_and_all_comparison_scores() -> None:
    solo: Arm = {"b": [1], "a": [0], "solo_only": [1]}
    indep: Arm = {"b": [1], "a": [1]}
    team: Arm = {"b": [0], "a": [0.5]}
    guard: Arm = {"a": [0.75], "b": [None], "guard_only": [1]}

    baseline = compute_pace_decomposition(solo, indep, team)
    assert baseline.missing == "drop"
    assert baseline.shared_tasks == ("a", "b")
    assert baseline.headcount == 0.5
    assert baseline.coordination == -0.75
    assert baseline.total == -0.25
    assert baseline.guard_effect is None
    assert baseline.total_with_guard is None

    result = compute_pace_decomposition(solo, indep, team, guard)
    assert result.shared_tasks == ("a",)
    assert result.dropped_tasks == {
        "b": ("guard",),
        "guard_only": ("solo", "indep", "team"),
        "solo_only": ("indep", "team", "guard"),
    }
    assert {role: summary.score for role, summary in result.arms.items()} == {
        "solo": 0.0,
        "indep": 1.0,
        "team": 0.5,
        "guard": 0.75,
    }
    assert result.arms["guard"].role == "guard"
    assert result.arms["guard"].shared_tasks == 1
    assert result.arms["guard"].total_trials == 1
    assert result.arms["guard"].measured_trials == 1
    assert result.arms["guard"].unmeasured_trials == 0
    assert result.headcount == 1.0
    assert result.coordination == -0.5
    assert result.total == 0.5
    assert result.guard_effect == 0.25
    assert result.total_with_guard == 0.75

    zero = compute_pace_decomposition(solo, indep, team, guard, missing="zero")
    assert zero.shared_tasks == ("a", "b")
    assert zero.arms["guard"].score == 0.375
    assert zero.arms["guard"].total_trials == 2
    assert zero.arms["guard"].measured_trials == 1
    assert zero.arms["guard"].unmeasured_trials == 1
    assert zero.headcount == baseline.headcount
    assert zero.coordination == baseline.coordination
    assert zero.total == baseline.total
    assert zero.guard_effect == 0.125
    assert zero.total_with_guard == -0.125


def test_pace_handles_large_finite_scores_and_cancelling_effects() -> None:
    result = compute_pace_decomposition(
        {"a": [1]}, {"a": [1e308, 1e308]}, {"a": [2]}, {"a": [3]}
    )

    assert result.arms["indep"].score == 1e308
    assert (result.headcount, result.coordination) == (1e308, -1e308)
    assert (result.total, result.guard_effect, result.total_with_guard) == (1, 1, 2)


@pytest.mark.parametrize(("missing", "score"), [("drop", 1.0), ("zero", 0.4)])
def test_pace_selects_reward_key_and_counts_missing_keys(
    missing: MissingPolicy, score: float
) -> None:
    solo: Arm = {
        "task": [
            2,
            cast(RewardDict, MappingProxyType({"quality": 0, "latency": 9})),
            {"latency": 3},
            {},
            {"latency": 2, "cost": 3},
        ]
    }
    indep: Arm = {"task": [{"quality": 1}]}
    team: Arm = {"task": [{"quality": 2.5}]}

    result = compute_pace_decomposition(
        solo, indep, team, reward_key="quality", missing=missing
    )

    assert result.metric == "quality"
    assert result.shared_tasks == ("task",)
    assert result.dropped_tasks == {}
    assert result.arms["solo"].score == pytest.approx(score)
    assert result.arms["solo"].total_trials == 5
    assert result.arms["solo"].measured_trials == 2
    assert result.arms["solo"].unmeasured_trials == 3
    assert result.arms["indep"].score == 1.0
    assert result.arms["team"].score == 2.5


def test_pace_extracts_single_key_without_selecting_a_reward_key() -> None:
    solo: Arm = {"task": [{}, {"custom": 2}, 0]}
    indep: Arm = {"task": [{"other": 1}]}
    team: Arm = {"task": [3]}

    result = compute_pace_decomposition(solo, indep, team)

    assert result.metric == "reward"
    assert result.arms["solo"].score == 1.0
    assert result.arms["solo"].measured_trials == 2
    assert result.arms["solo"].unmeasured_trials == 1
    assert result.arms["indep"].score == 1.0
    assert result.arms["team"].score == 3.0


@pytest.mark.parametrize("missing", ["drop", "zero"])
def test_pace_rejects_multi_key_mapping_without_reward_key(
    missing: MissingPolicy,
) -> None:
    solo: Arm = {"task": [1, {"quality": 1, "latency": 2}]}
    arm: Arm = {"task": [1]}

    with pytest.raises(ValueError, match="reward_key"):
        compute_pace_decomposition(solo, arm, arm, missing=missing)


@pytest.mark.parametrize(
    ("solo", "indep", "team", "guard", "missing"),
    [
        ({}, {}, {}, None, "drop"),
        ({"a": [1]}, {"b": [1]}, {"c": [1]}, None, "drop"),
        ({"a": []}, {"a": [1]}, {"a": [1]}, None, "drop"),
        ({"a": []}, {"a": [1]}, {"a": [1]}, None, "zero"),
        ({"a": [None, {}]}, {"a": [1]}, {"a": [1]}, None, "drop"),
        ({"a": [1]}, {"a": [1]}, {"a": [1]}, {}, "drop"),
    ],
)
def test_pace_rejects_empty_shared_cohorts(
    solo: Arm, indep: Arm, team: Arm, guard: Arm | None, missing: MissingPolicy
) -> None:
    with pytest.raises(ValueError):
        compute_pace_decomposition(solo, indep, team, guard, missing=missing)


@pytest.mark.parametrize("missing", ["drop", "zero"])
@pytest.mark.parametrize(
    "invalid_reward", [True, False, float("nan"), float("inf"), float("-inf"), "1"]
)
def test_pace_rejects_invalid_scalar_and_mapping_rewards(
    missing: MissingPolicy, invalid_reward: object
) -> None:
    reward = cast(NumericReward, invalid_reward)
    arm: Arm = {"task": [1]}

    with pytest.raises(ValueError):
        compute_pace_decomposition({"task": [1, reward]}, arm, arm, missing=missing)
    with pytest.raises(ValueError):
        compute_pace_decomposition(
            arm, arm, {"task": [{"quality": reward}, 1]}, missing=missing
        )
    with pytest.raises(ValueError):
        compute_pace_decomposition(
            arm,
            arm,
            arm,
            {"task": [1, {"quality": reward, "latency": 1}]},
            reward_key="quality",
            missing=missing,
        )


def test_pace_rejects_invalid_missing_policy() -> None:
    arm: Arm = {"task": [1]}
    with pytest.raises(ValueError):
        compute_pace_decomposition(arm, arm, arm, missing=cast(MissingPolicy, "ignore"))
