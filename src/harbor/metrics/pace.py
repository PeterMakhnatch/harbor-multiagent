from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from statistics import StatisticsError, mean
from typing import Literal

from harbor.metrics.base import (
    MissingPolicy,
    NumericReward,
    RewardDict,
    validate_missing_policy,
    validate_numeric_reward,
)

_Role = Literal["solo", "indep", "team", "guard"]
_TrialReward = RewardDict | NumericReward | None
_ArmTrials = Mapping[str, Sequence[_TrialReward]]


@dataclass(frozen=True)
class PaceArmSummary:
    role: _Role
    shared_tasks: int
    total_trials: int
    measured_trials: int
    unmeasured_trials: int
    score: float


@dataclass(frozen=True)
class PaceDecomposition:
    metric: str
    missing: MissingPolicy
    shared_tasks: tuple[str, ...]
    dropped_tasks: dict[str, tuple[str, ...]]
    arms: dict[str, PaceArmSummary]
    headcount: float
    coordination: float
    total: float
    guard_effect: float | None = None
    total_with_guard: float | None = None


@dataclass(frozen=True)
class _TaskSummary:
    score: float
    total_trials: int
    measured_trials: int


def _extract_reward(
    trial: _TrialReward, reward_key: str | None
) -> NumericReward | None:
    value: object = trial
    if isinstance(trial, Mapping):
        if reward_key is not None:
            value = trial.get(reward_key)
        elif len(trial) > 1:
            raise ValueError("reward_key is required for multi-key rewards")
        else:
            value = next(iter(trial.values()), None)
    return None if value is None else validate_numeric_reward(value)


def _summarize_task(
    trials: Sequence[_TrialReward], reward_key: str | None, missing: MissingPolicy
) -> _TaskSummary | None:
    measured = 0

    def values() -> Iterator[NumericReward]:
        nonlocal measured
        for trial in trials:
            reward = _extract_reward(trial, reward_key)
            if reward is not None:
                measured += 1
                yield reward
            elif missing == "zero":
                yield 0

    try:
        score = float(mean(values()))
    except StatisticsError:
        return None
    return _TaskSummary(score, len(trials), measured)


def _check_accounting(total: float, *effects: float) -> None:
    scale = max(1.0, abs(total), *(abs(effect) for effect in effects))
    residual = total / scale - sum(effect / scale for effect in effects)
    if not abs(residual) <= 1e-12:
        raise ArithmeticError("PACE effects do not sum to the total within tolerance")


def compute_pace_decomposition(
    solo: _ArmTrials,
    indep: _ArmTrials,
    team: _ArmTrials,
    guard: _ArmTrials | None = None,
    *,
    reward_key: str | None = None,
    missing: MissingPolicy = "drop",
) -> PaceDecomposition:
    """Compare arms on the same tasks, weighting each shared task equally.

    Zero imputation affects scores and task eligibility, not measured-trial counts.
    """
    validate_missing_policy(missing)
    inputs: dict[_Role, _ArmTrials] = {"solo": solo, "indep": indep, "team": team}
    if guard is not None:
        inputs["guard"] = guard

    all_tasks: set[str] = set()
    eligible: dict[_Role, dict[str, _TaskSummary]] = {}
    for role, arm in inputs.items():
        summaries: dict[str, _TaskSummary] = {}
        for task, trials in arm.items():
            all_tasks.add(task)
            summary = _summarize_task(trials, reward_key, missing)
            if summary is not None:
                summaries[task] = summary
        eligible[role] = summaries

    shared: list[str] = []
    dropped_tasks: dict[str, tuple[str, ...]] = {}
    for task in sorted(all_tasks):
        absent = tuple(role for role, tasks in eligible.items() if task not in tasks)
        if absent:
            dropped_tasks[task] = absent
        else:
            shared.append(task)
    if not shared:
        raise ValueError("No shared measured tasks across all arms")

    arms: dict[str, PaceArmSummary] = {}
    for role, tasks in eligible.items():
        total_trials = sum(tasks[task].total_trials for task in shared)
        measured_trials = sum(tasks[task].measured_trials for task in shared)
        arms[role] = PaceArmSummary(
            role=role,
            shared_tasks=len(shared),
            total_trials=total_trials,
            measured_trials=measured_trials,
            unmeasured_trials=total_trials - measured_trials,
            score=mean(tasks[task].score for task in shared),
        )

    headcount = arms["indep"].score - arms["solo"].score
    coordination = arms["team"].score - arms["indep"].score
    total = arms["team"].score - arms["solo"].score
    _check_accounting(total, headcount, coordination)
    guard_effect = total_with_guard = None
    if guard is not None:
        guard_effect = arms["guard"].score - arms["team"].score
        total_with_guard = arms["guard"].score - arms["solo"].score
        _check_accounting(total_with_guard, headcount, coordination, guard_effect)

    return PaceDecomposition(
        metric=reward_key if reward_key is not None else "reward",
        missing=missing,
        shared_tasks=tuple(shared),
        dropped_tasks=dropped_tasks,
        arms=arms,
        headcount=headcount,
        coordination=coordination,
        total=total,
        guard_effect=guard_effect,
        total_with_guard=total_with_guard,
    )
