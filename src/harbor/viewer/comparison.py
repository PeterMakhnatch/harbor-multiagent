"""Comparison presentation shared by folder and rollout API sources."""

import math
from collections.abc import Iterable
from statistics import mean

from harbor.viewer.models import (
    ComparisonAgentModel,
    ComparisonCell,
    ComparisonGridData,
    ComparisonTask,
    TaskSummary,
)


def _finite_or_none(value: float | None) -> float | None:
    return value if value is not None and math.isfinite(value) else None


def _mean_reward(cells: Iterable[ComparisonCell]) -> float | None:
    rewards = [cell.avg_reward for cell in cells if cell.avg_reward is not None]
    return mean(rewards) if rewards else None


def _reward_order(reward: float | None) -> float:
    return -reward if reward is not None else math.inf


def build_comparison(
    summaries_by_job: dict[str, list[TaskSummary]],
    job_labels: dict[str, str] | None = None,
) -> ComparisonGridData:
    # Collect all task summaries from all jobs
    # Group by (source, task_name) for tasks and (job_name, agent_name, model_provider, model_name) for agent_models
    tasks_set: set[tuple[str | None, str, str | None]] = set()
    agent_models_set: set[tuple[str, str | None, str | None, str | None]] = set()
    # cells[task_key][am_key] = ComparisonCell
    cells: dict[str, dict[str, ComparisonCell]] = {}

    for job_name, summaries in summaries_by_job.items():
        for summary in summaries:
            task_key = (
                summary.task_digest or f"{summary.source or ''}::{summary.task_name}"
            )
            am_key = f"{job_name}::{summary.agent_name or ''}::{summary.model_provider or ''}::{summary.model_name or ''}"

            tasks_set.add((summary.source, summary.task_name, summary.task_digest))
            agent_models_set.add(
                (
                    job_name,
                    summary.agent_name,
                    summary.model_provider,
                    summary.model_name,
                )
            )

            if task_key not in cells:
                cells[task_key] = {}

            cells[task_key][am_key] = ComparisonCell(
                job_name=job_name,
                job_display_name=(job_labels or {}).get(job_name),
                avg_reward=_finite_or_none(summary.avg_reward),
                avg_duration_ms=_finite_or_none(summary.avg_duration_ms),
                avg_cost_usd=_finite_or_none(summary.avg_cost_usd),
                avg_tokens=_finite_or_none(summary.avg_tokens),
                n_trials=summary.n_trials,
                n_completed=summary.n_completed,
            )

    # Calculate average reward per task (across all agent_models)
    task_avg_rewards = {
        task_key: _mean_reward(task_cells.values())
        for task_key, task_cells in cells.items()
    }

    # Build task list sorted by average reward (high to low), then alphabetically
    tasks = sorted(
        [
            ComparisonTask(
                source=source,
                task_name=task_name,
                key=digest or f"{source or ''}::{task_name}",
            )
            for source, task_name, digest in tasks_set
        ],
        key=lambda t: (
            _reward_order(task_avg_rewards[t.key]),
            t.source or "",
            t.task_name,
            t.key,
            t.source is not None,
        ),
    )

    # Calculate average reward per agent_model (across all tasks)
    am_avg_rewards: dict[str, float | None] = {}
    for job_name, agent_name, model_provider, model_name in agent_models_set:
        am_key = f"{job_name}::{agent_name or ''}::{model_provider or ''}::{model_name or ''}"
        am_avg_rewards[am_key] = _mean_reward(
            task_cells[am_key] for task_cells in cells.values() if am_key in task_cells
        )

    # Build agent_model list sorted by average reward (high to low), then alphabetically
    agent_models = sorted(
        [
            ComparisonAgentModel(
                job_name=job_name,
                job_display_name=(job_labels or {}).get(job_name),
                agent_name=agent_name,
                model_provider=model_provider,
                model_name=model_name,
                key=f"{job_name}::{agent_name or ''}::{model_provider or ''}::{model_name or ''}",
            )
            for job_name, agent_name, model_provider, model_name in agent_models_set
        ],
        key=lambda am: (
            _reward_order(am_avg_rewards[am.key]),
            am.job_name,
            am.agent_name or "",
            am.model_provider or "",
            am.model_name or "",
            am.agent_name is not None,
            am.model_provider is not None,
            am.model_name is not None,
        ),
    )

    return ComparisonGridData(
        tasks=tasks,
        agent_models=agent_models,
        cells=cells,
    )
