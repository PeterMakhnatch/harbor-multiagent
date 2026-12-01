from abc import ABC, abstractmethod
from collections.abc import Callable
from math import isfinite
from typing import Literal

NumericReward = float | int
RewardDict = dict[str, NumericReward]
MissingPolicy = Literal["zero", "drop"]
MISSING_POLICIES = ("zero", "drop")


class BaseMetric[T](ABC):
    @abstractmethod
    def compute(self, rewards: list[T | None]) -> dict[str, float | int]:
        pass


def validate_missing_policy(missing: MissingPolicy) -> MissingPolicy:
    if missing not in MISSING_POLICIES:
        raise ValueError(
            f"Invalid missing policy {missing!r}; expected {MISSING_POLICIES}"
        )
    return missing


def validate_numeric_reward(value: object) -> NumericReward:
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or (isinstance(value, float) and not isfinite(value))
    ):
        raise ValueError(f"Expected a finite numeric reward, got {value!r}")
    return value


def aggregate_reward_dicts(
    rewards: list[RewardDict | None],
    metric_name: str,
    aggregate: Callable[[list[NumericReward]], NumericReward],
    *,
    missing: MissingPolicy = "zero",
) -> RewardDict:
    validate_missing_policy(missing)
    if not rewards:
        return {}

    reward_keys = sorted(
        {key for reward in rewards if reward is not None for key in reward}
    )

    if not reward_keys:
        return {metric_name: aggregate([0] * len(rewards))} if missing == "zero" else {}

    result: RewardDict = {}
    for key in reward_keys:
        values: list[NumericReward] = []
        for reward in rewards:
            if reward is not None and key in reward:
                values.append(validate_numeric_reward(reward[key]))
            elif missing == "zero":
                values.append(0)
        if values:
            result[metric_name if len(reward_keys) == 1 else key] = aggregate(values)
    return result
