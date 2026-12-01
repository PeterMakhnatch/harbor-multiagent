from typing import override

from harbor.metrics.base import (
    BaseMetric,
    MissingPolicy,
    RewardDict,
    aggregate_reward_dicts,
    validate_missing_policy,
)


class Mean(BaseMetric[RewardDict]):
    def __init__(self, *, missing: MissingPolicy = "zero") -> None:
        self._missing = validate_missing_policy(missing)

    @override
    def compute(self, rewards: list[RewardDict | None]) -> RewardDict:
        return aggregate_reward_dicts(
            rewards,
            metric_name="mean",
            aggregate=lambda values: sum(values) / len(values),
            missing=self._missing,
        )
