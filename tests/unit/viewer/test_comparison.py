import math

import pytest

from harbor.viewer.comparison import build_comparison
from harbor.viewer.models import TaskSummary


@pytest.mark.unit
@pytest.mark.parametrize(
    "metrics,expected",
    [
        ((math.nan, 0.0, math.inf, 128.0), (None, 0.0, None, 128.0)),
        ((1.5, -math.inf, None, math.nan), (1.5, None, None, None)),
    ],
)
def test_comparison_normalizes_nonfinite_cell_metrics(metrics, expected) -> None:
    summary = TaskSummary(
        task_name="task",
        avg_reward=metrics[0],
        avg_duration_ms=metrics[1],
        avg_cost_usd=metrics[2],
        avg_tokens=metrics[3],
    )
    grid = build_comparison({"job": [summary]})
    cell = grid.cells[grid.tasks[0].key][grid.agent_models[0].key]
    assert (
        cell.avg_reward,
        cell.avg_duration_ms,
        cell.avg_cost_usd,
        cell.avg_tokens,
    ) == expected


def _summaries(rewards: dict[str, float | None]) -> list[TaskSummary]:
    return [
        TaskSummary(task_name=task, avg_reward=reward)
        for task, reward in rewards.items()
    ]


def _reverse(
    jobs: dict[str, list[TaskSummary]],
) -> dict[str, list[TaskSummary]]:
    return {
        name: list(reversed(summaries)) for name, summaries in reversed(jobs.items())
    }


@pytest.mark.unit
def test_comparison_ranks_only_available_rewards_including_zero() -> None:
    jobs = {
        "a-mid": _summaries(
            {
                "a-zero": 0.75,
                "aa-control": 0.5,
                "b-valid": math.inf,
                "d-missing": -math.inf,
            }
        ),
        "aa-missing": _summaries({"a-zero": math.nan, "d-missing": None}),
        "b-negative": _summaries({"c-negative": -0.25, "d-missing": None}),
        "z-zero": _summaries({"a-zero": 0.0, "b-valid": 1.0, "c-negative": None}),
    }

    grid = build_comparison(jobs)

    assert [task.task_name for task in grid.tasks] == [
        "b-valid",
        "aa-control",
        "a-zero",
        "c-negative",
        "d-missing",
    ]
    assert [am.job_name for am in grid.agent_models] == [
        "a-mid",
        "z-zero",
        "b-negative",
        "aa-missing",
    ]
    assert build_comparison(_reverse(jobs)) == grid


@pytest.mark.unit
def test_comparison_orders_ambiguous_labels_with_all_rewards_missing() -> None:
    jobs = {
        "job": [
            TaskSummary(
                task_name="same",
                task_digest=digest,
                source=source,
                agent_name=agent_name,
                model_provider=provider,
                model_name=model_name,
                avg_reward=reward,
            )
            for digest, source, agent_name, provider, model_name, reward in [
                ("b", "", "", None, None, math.nan),
                ("a", "", None, "", None, math.inf),
                ("b", None, None, None, "", -math.inf),
                ("a", None, None, None, None, None),
            ]
        ],
    }

    grid = build_comparison(jobs)

    assert [(task.key, task.source) for task in grid.tasks] == [
        ("a", None),
        ("a", ""),
        ("b", None),
        ("b", ""),
    ]
    assert [
        (am.agent_name, am.model_provider, am.model_name) for am in grid.agent_models
    ] == [
        (None, None, None),
        (None, None, ""),
        (None, "", None),
        ("", None, None),
    ]
    assert build_comparison(_reverse(jobs)) == grid


@pytest.mark.unit
def test_comparison_means_are_independent_of_finite_reward_order() -> None:
    jobs = {
        "x-positive": _summaries({"z-cancel": 1e16}),
        "z-cancel": _summaries(
            {"x-positive": 1e16, "z-cancel": 1.0, "y-negative": -1e16}
        ),
        "y-negative": _summaries({"z-cancel": -1e16}),
        "w-control": _summaries({"w-control": 0.25}),
    }
    expected_order = ["x-positive", "z-cancel", "w-control", "y-negative"]

    grid = build_comparison(jobs)

    assert [task.task_name for task in grid.tasks] == expected_order
    assert [am.job_name for am in grid.agent_models] == expected_order
    assert build_comparison(_reverse(jobs)) == grid
