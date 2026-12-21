from collections import defaultdict
from collections.abc import Callable, Iterator
from dataclasses import dataclass

from harbor.models.job.result import JobStats
from harbor.models.trial.result import TrialResult


@dataclass(frozen=True, slots=True)
class RosterReliability:
    eval_key: str
    pass_at_k: dict[int, float]
    pass_pow_k: dict[int, float]
    n_tasks: int
    min_trials_per_task: int


@dataclass(slots=True)
class _TaskCounts:
    n_trials: int = 0
    n_successes: int = 0


def _format_agent_evals_key(trial_result: TrialResult) -> str:
    agent = trial_result.agent_info
    return JobStats.format_agent_evals_key(
        agent.name,
        agent.model_info.name if agent.model_info else None,
        trial_result.source or "adhoc",
    )


def format_roster_evals_key(trial_result: TrialResult) -> str:
    if not trial_result.seat_results:
        return _format_agent_evals_key(trial_result)

    roles = []
    for seat in sorted(trial_result.seat_results, key=lambda seat: seat.seat):
        agent = seat.agent_info
        agent_name = agent.name if agent else "unknown"
        model_name = agent.model_info.name if agent and agent.model_info else "-"
        roles.append(f"{seat.seat}={agent_name}@{model_name}")
    return f"{','.join(roles)}@{trial_result.source or 'adhoc'}"


def compute_pass_at_k_by_evals(
    trial_results: list[TrialResult],
) -> dict[str, dict[int, float]]:
    return _compute_metric_by_groups(
        trial_results, _format_agent_evals_key, _pass_at_k_for_task
    )


def compute_pass_pow_k_by_evals(
    trial_results: list[TrialResult],
) -> dict[str, dict[int, float]]:
    return _compute_metric_by_groups(
        trial_results, _format_agent_evals_key, _pass_pow_k_for_task
    )


def compute_reliability_by_roster(
    trial_results: list[TrialResult],
) -> dict[str, RosterReliability]:
    reliability = {}
    for eval_key, task_counts, min_trials_per_task, k_values in _eligible_groups(
        trial_results, format_roster_evals_key
    ):
        pass_at_k = _compute_metric(task_counts, k_values, _pass_at_k_for_task)
        pass_pow_k = _compute_metric(task_counts, k_values, _pass_pow_k_for_task)
        for k in k_values:
            if not (
                -1e-12 <= pass_pow_k[k] <= pass_at_k[k] + 1e-12
                and pass_at_k[k] <= 1.0 + 1e-12
            ):
                raise AssertionError(
                    f"Invalid roster reliability for {eval_key}, k={k}: "
                    f"pass^k={pass_pow_k[k]}, pass@k={pass_at_k[k]}"
                )
        reliability[eval_key] = RosterReliability(
            eval_key=eval_key,
            pass_at_k=pass_at_k,
            pass_pow_k=pass_pow_k,
            n_tasks=len(task_counts),
            min_trials_per_task=min_trials_per_task,
        )
    return reliability


def _compute_pass_at_k_for_trials(trial_results: list[TrialResult]) -> dict[int, float]:
    return _compute_metric_by_groups(
        trial_results, lambda _: "", _pass_at_k_for_task
    ).get("", {})


def _compute_metric_by_groups(
    trial_results: list[TrialResult],
    format_key: Callable[[TrialResult], str],
    metric: Callable[[int, int, int], float],
) -> dict[str, dict[int, float]]:
    return {
        eval_key: _compute_metric(task_counts, k_values, metric)
        for eval_key, task_counts, _, k_values in _eligible_groups(
            trial_results, format_key
        )
    }


def _eligible_groups(
    trial_results: list[TrialResult],
    format_key: Callable[[TrialResult], str],
) -> Iterator[tuple[str, dict[str, _TaskCounts], int, list[int]]]:
    groups: defaultdict[str, defaultdict[str, _TaskCounts] | None] = defaultdict(
        lambda: defaultdict(_TaskCounts)
    )
    for trial_result in trial_results:
        eval_key = format_key(trial_result)
        task_counts = groups[eval_key]
        if task_counts is None or not trial_result.reward_valid:
            continue
        rewards = (
            trial_result.verifier_result.rewards
            if trial_result.verifier_result is not None
            else None
        )
        if rewards is None:
            continue
        if len(rewards) != 1:
            groups[eval_key] = None
            continue

        reward_value = next(iter(rewards.values()))
        if (
            isinstance(reward_value, bool)
            or not isinstance(reward_value, int | float)
            or reward_value not in (0, 1)
        ):
            groups[eval_key] = None
            continue

        counts = task_counts[trial_result.task_name]
        counts.n_trials += 1
        counts.n_successes += int(reward_value)

    for eval_key, task_counts in groups.items():
        if not task_counts:
            continue
        min_trials_per_task = min(counts.n_trials for counts in task_counts.values())
        if k_values := _eligible_k_values(min_trials_per_task):
            yield eval_key, task_counts, min_trials_per_task, k_values


def _compute_metric(
    task_counts: dict[str, _TaskCounts],
    k_values: list[int],
    metric: Callable[[int, int, int], float],
) -> dict[int, float]:
    return {
        k: sum(
            metric(counts.n_trials, counts.n_successes, k)
            for counts in task_counts.values()
        )
        / len(task_counts)
        for k in k_values
    }


def _eligible_k_values(max_k: int) -> list[int]:
    k_values: set[int] = set()

    k = 2
    while k <= max_k:
        k_values.add(k)
        k *= 2

    k = 5
    while k <= max_k:
        k_values.add(k)
        k += 5

    return sorted(k_values)


def _pass_at_k_for_task(n: int, c: int, k: int) -> float:
    if n - c < k:
        return 1.0

    product = 1.0
    for i in range(k):
        product *= (n - c - i) / (n - i)
    return 1.0 - product


def _pass_pow_k_for_task(n: int, c: int, k: int) -> float:
    if k <= 0 or k > n:
        raise ValueError(f"k must be between 1 and n={n}, got {k}")
    if c < k:
        return 0.0
    if c == n:
        return 1.0

    product = 1.0
    for i in range(k):
        product *= (c - i) / (n - i)
    return product
