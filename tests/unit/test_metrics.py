from typing import cast

import pytest

from harbor.metrics.base import (
    MissingPolicy,
    NumericReward,
    RewardDict,
    aggregate_reward_dicts,
)
from harbor.metrics.max import Max
from harbor.metrics.mean import Mean
from harbor.metrics.min import Min
from harbor.metrics.sum import Sum


def test_mean_preserves_single_key_output_shape() -> None:
    rewards = [{"reward": 1.0}, {"reward": 0.0}, None]

    assert Mean().compute(rewards) == {"mean": 1.0 / 3.0}


def test_built_in_metrics_aggregate_multi_key_rewards() -> None:
    rewards = [
        {"correctness": 1.0, "style": 0.5},
        {"correctness": 0.5, "efficiency": 1.0},
        None,
    ]

    assert Mean().compute(rewards) == {
        "correctness": 0.5,
        "efficiency": 1.0 / 3.0,
        "style": 1.0 / 6.0,
    }
    assert Sum().compute(rewards) == {
        "correctness": 1.5,
        "efficiency": 1.0,
        "style": 0.5,
    }
    assert Min().compute(rewards) == {
        "correctness": 0,
        "efficiency": 0,
        "style": 0,
    }
    assert Max().compute(rewards) == {
        "correctness": 1.0,
        "efficiency": 1.0,
        "style": 0.5,
    }


def test_missing_multi_key_rewards_are_zero() -> None:
    rewards = [
        {"correctness": 1.0},
        {"style": 0.5},
        {},
    ]

    assert Mean().compute(rewards) == {
        "correctness": 1.0 / 3.0,
        "style": 1.0 / 6.0,
    }


def test_mean_drop_preserves_measured_zero() -> None:
    rewards = [{"reward": 1.0}, {"reward": 0.0}, None]

    assert Mean(missing="drop").compute(rewards) == {"mean": 0.5}


@pytest.mark.parametrize(
    ("metric_type", "metric_name", "zero_score", "drop_score"),
    [
        (Mean, "mean", -0.5, -2.0),
        (Min, "min", -2, -2),
        (Max, "max", 0, -2),
        (Sum, "sum", -2, -2),
    ],
)
def test_single_key_missing_and_empty_dicts(
    metric_type: type[Mean | Min | Max | Sum],
    metric_name: str,
    zero_score: NumericReward,
    drop_score: NumericReward,
) -> None:
    rewards: list[RewardDict | None] = [{"score": -2}, None, {}, None]

    assert metric_type(missing="zero").compute(rewards) == {metric_name: zero_score}
    assert metric_type(missing="drop").compute(rewards) == {metric_name: drop_score}


def test_multi_key_drop_uses_measured_values_for_each_key() -> None:
    rewards: list[RewardDict | None] = [
        {"correctness": 1.0, "style": -0.5},
        {"correctness": 0.0, "efficiency": 1.0},
        {},
        None,
    ]

    assert Mean(missing="drop").compute(rewards) == {
        "correctness": 0.5,
        "efficiency": 1.0,
        "style": -0.5,
    }
    assert Min(missing="drop").compute(rewards) == {
        "correctness": 0.0,
        "efficiency": 1.0,
        "style": -0.5,
    }
    assert Max(missing="drop").compute(rewards) == {
        "correctness": 1.0,
        "efficiency": 1.0,
        "style": -0.5,
    }
    assert Sum(missing="drop").compute(rewards) == {
        "correctness": 1.0,
        "efficiency": 1.0,
        "style": -0.5,
    }
    assert Mean(missing="zero").compute(rewards) == {
        "correctness": 0.25,
        "efficiency": 0.25,
        "style": -0.125,
    }
    assert Min(missing="zero").compute(rewards)["efficiency"] == 0
    assert Max(missing="zero").compute(rewards)["style"] == 0


@pytest.mark.parametrize(
    ("metric_type", "metric_name"),
    [(Mean, "mean"), (Min, "min"), (Max, "max"), (Sum, "sum")],
)
def test_empty_and_unmeasured_rewards(
    metric_type: type[Mean | Min | Max | Sum], metric_name: str
) -> None:
    assert metric_type().compute([]) == {}
    assert metric_type(missing="drop").compute([]) == {}
    assert metric_type().compute([None, {}]) == {metric_name: 0}
    assert metric_type(missing="drop").compute([None, {}]) == {}


@pytest.mark.parametrize("metric_type", [Mean, Min, Max, Sum])
@pytest.mark.parametrize("missing", ["zero", "drop"])
@pytest.mark.parametrize(
    "invalid_reward",
    [True, False, float("nan"), float("inf"), float("-inf"), "1", None],
)
def test_builtin_metrics_reject_invalid_rewards(
    metric_type: type[Mean | Min | Max | Sum],
    missing: MissingPolicy,
    invalid_reward: object,
) -> None:
    reward = cast(NumericReward, invalid_reward)
    with pytest.raises(ValueError):
        metric_type(missing=missing).compute([{"reward": reward}, {"reward": 1}])
    with pytest.raises(ValueError):
        metric_type(missing=missing).compute([{"a": 1, "b": reward}, {"a": 2}])


@pytest.mark.parametrize("metric_type", [Mean, Min, Max, Sum])
def test_builtin_metrics_reject_invalid_missing_policy(
    metric_type: type[Mean | Min | Max | Sum],
) -> None:
    with pytest.raises(ValueError):
        metric_type(missing=cast(MissingPolicy, "ignore"))


@pytest.mark.parametrize("rewards", [[], [{"reward": 1}]])
def test_aggregate_rejects_invalid_missing_policy(
    rewards: list[RewardDict | None],
) -> None:
    with pytest.raises(ValueError):
        aggregate_reward_dicts(
            rewards, "sum", sum, missing=cast(MissingPolicy, "ignore")
        )
