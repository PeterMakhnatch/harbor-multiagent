"""Group server evaluation results without downloading individual rollouts."""

import json
import math
from dataclasses import dataclass, field
from uuid import UUID

from rich.table import Table
from rich.text import Text

from harbor.server.models import (
    MeanAggregate,
    QueryRequest,
    QueryResponse,
    QueryRows,
    SqlValue,
)

_LATEST = """
WITH latest AS (
    SELECT id, task_source AS source, agent_name AS agent,
           model_name AS model, reasoning_effort AS effort,
           json_remove(coalesce(json_extract(config, '$.agent.kwargs'), '{}'),
                       '$.reasoning_effort') AS options
    FROM rollout WHERE job_id = ? AND is_latest_attempt
)
"""
_DIMENSIONS = "source, agent, model, effort, options"
_UNAVAILABLE = "Grouped results are unavailable."


def _reject_json_constant(_: str) -> None:
    raise ValueError(_UNAVAILABLE)


def _required_value(row: dict[str, SqlValue], name: str) -> SqlValue:
    try:
        return row[name]
    except KeyError as exc:
        raise ValueError(_UNAVAILABLE) from exc


def _count(row: dict[str, SqlValue], name: str) -> int:
    value = _required_value(row, name)
    if value is None:
        return 0
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError(_UNAVAILABLE)
    return value


def _mean(row: dict[str, SqlValue]) -> float:
    value = _required_value(row, "mean")
    if value is None:
        return 0.0
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(_UNAVAILABLE)
    try:
        mean = float(value)
    except OverflowError as exc:
        raise ValueError(_UNAVAILABLE) from exc
    if not math.isfinite(mean):
        raise ValueError(_UNAVAILABLE)
    return mean


def results_request(job_id: UUID) -> QueryRequest:
    return QueryRequest(
        root=[
            (
                _LATEST + f"SELECT {_DIMENSIONS}, count(*) AS total FROM latest "
                f"GROUP BY {_DIMENSIONS} ORDER BY {_DIMENSIONS}",
                str(job_id),
            ),
            (
                _LATEST + f"SELECT {_DIMENSIONS}, reward_key, avg(value) AS mean, "
                "count(value) AS scored FROM latest "
                "JOIN rollout_reward ON rollout_reward.rollout_id = latest.id "
                f"GROUP BY {_DIMENSIONS}, reward_key ORDER BY {_DIMENSIONS}, reward_key",
                str(job_id),
            ),
        ]
    )


@dataclass(frozen=True)
class ResultKey:
    source: str | None
    agent: str | None
    model: str | None
    effort: str | None
    options: str

    @classmethod
    def from_row(cls, row: dict[str, SqlValue]) -> "ResultKey":
        def dimension(name: str) -> str | None:
            value = _required_value(row, name)
            return str(value) if value is not None else None

        raw_options = _required_value(row, "options")
        if not isinstance(raw_options, str):
            raise ValueError(_UNAVAILABLE)
        try:
            options = json.dumps(
                json.loads(raw_options, parse_constant=_reject_json_constant),
                sort_keys=True,
                allow_nan=False,
            )
        except (ValueError, RecursionError) as exc:
            raise ValueError(_UNAVAILABLE) from exc
        return cls(
            dimension("source"),
            dimension("agent"),
            dimension("model"),
            dimension("effort"),
            options,
        )


@dataclass
class ResultGroup:
    key: ResultKey
    total: int = 0
    rewards: dict[str, MeanAggregate] = field(default_factory=dict)


def group_results(response: QueryResponse) -> list[ResultGroup]:
    if len(response.results) != 2:
        raise ValueError(_UNAVAILABLE)
    totals, scores = response.results
    if not isinstance(totals, QueryRows) or not isinstance(scores, QueryRows):
        raise ValueError(_UNAVAILABLE)
    groups: dict[ResultKey, ResultGroup] = {}
    for row in totals.rows:
        key = ResultKey.from_row(row)
        group = groups.setdefault(key, ResultGroup(key))
        group.total += _count(row, "total")
    for row in scores.rows:
        group = groups.get(ResultKey.from_row(row))
        if group is None:
            raise ValueError(_UNAVAILABLE)
        reward_key = _required_value(row, "reward_key")
        if not isinstance(reward_key, str) or not reward_key:
            raise ValueError(_UNAVAILABLE)
        reward = group.rewards.setdefault(reward_key, MeanAggregate())
        count = _count(row, "scored")
        mean = _mean(row)
        total = (reward.mean or 0) * reward.count + mean * count
        reward.count += count
        reward.mean = total / reward.count if reward.count else None
    return list(groups.values())


def results_table(groups: list[ResultGroup]) -> Table:
    table = Table(show_header=True)
    for label in ("Source", "Agent", "Model", "Effort"):
        table.add_column(label)
    show_metric = any(
        metric != "reward" for group in groups for metric in group.rewards
    )
    if show_metric:
        table.add_column("Metric")
    table.add_column("Score", justify="right")
    table.add_column("Scored/Total", justify="right")
    for group in groups:
        key = group.key
        base = [
            key.source or "adhoc",
            key.agent or "—",
            key.model or "—",
            key.effort or "—",
        ]
        for metric, reward in (group.rewards or {"": MeanAggregate()}).items():
            cells = [
                *base,
                *([metric or "—"] if show_metric else []),
                f"{reward.mean:.3f}" if reward.mean is not None else "—",
                f"{reward.count}/{group.total}",
            ]
            table.add_row(*(Text(cell) for cell in cells))
    return table
