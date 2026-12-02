"""Viewer-owned SQL over the rollout API's public views."""

import math
from uuid import UUID

from harbor.server.models import (
    APIError,
    JobFilters,
    QueryResponse,
    QueryError,
    SqlValue,
)
from harbor.models.job.result import AgentDatasetStats, JobStats
from pydantic import Json, TypeAdapter, ValidationError
from harbor.server.listing import predicates
from harbor.viewer.sources.base import ViewerSource
from harbor.viewer.models import evals_from_rewards, TaskSummary


REWARDS = TypeAdapter(Json[dict[str, float | None]])
ERROR_TYPES = TypeAdapter(Json[list[str | None]])
FINITE_RANGE = "BETWEEN -1.7976931348623157e308 AND 1.7976931348623157e308"


def _decode_rewards(value: SqlValue) -> dict[str, float]:
    if value is None:
        return {}
    try:
        rewards = REWARDS.validate_python(value)
    except ValidationError as exc:
        raise APIError(
            "BadGateway", "Invalid reward aggregate from rollout server.", 502
        ) from exc
    return {
        key: reward
        for key, reward in rewards.items()
        if reward is not None and math.isfinite(reward)
    }


def _decode_error_types(value: SqlValue) -> list[str]:
    try:
        names = ERROR_TYPES.validate_python(value)
    except ValidationError as exc:
        raise APIError(
            "BadGateway", "Invalid error type aggregate from rollout server.", 502
        ) from exc
    return [name for name in names if name is not None]


async def sql(
    source: ViewerSource, statement: str, values: list[SqlValue] | None = None
) -> list[dict[str, SqlValue]]:
    payload = await source.read("query", {"statements": [[statement, *(values or [])]]})
    try:
        response = QueryResponse.model_validate(payload)
    except ValidationError as exc:
        raise APIError(
            "BadGateway", "Invalid query response from rollout server.", 502
        ) from exc
    if not response.results:
        raise APIError(
            "BadGateway", "Rollout server returned an empty query response.", 502
        )
    result = response.results[0]
    if isinstance(result, QueryError):
        raise APIError("BadGateway", result.error_v2.message, 502)
    return result.rows


async def cohort_evals(
    source: ViewerSource, job_id: UUID
) -> dict[str, AgentDatasetStats]:
    rows = await sql(
        source,
        f"""
        WITH selected AS (SELECT * FROM rollout WHERE job_id = ? AND is_latest_attempt), counts AS (
          SELECT r.agent_name, r.model_name, r.task_source, count(*) AS n_trials,
          sum(EXISTS (SELECT 1 FROM rollout_error e WHERE e.rollout_id = r.id AND NOT e.is_cancellation)) AS n_errors
          FROM selected r GROUP BY r.agent_name, r.model_name, r.task_source
        ), means AS (
          SELECT r.agent_name, r.model_name, r.task_source, rr.reward_key, avg(rr.value) AS mean
          FROM selected r JOIN rollout_reward rr ON rr.rollout_id = r.id
          WHERE rr.value {FINITE_RANGE}
          GROUP BY r.agent_name, r.model_name, r.task_source, rr.reward_key
          HAVING mean {FINITE_RANGE}
        ), rewards AS (
          SELECT agent_name, model_name, task_source, json_group_object(reward_key, mean) AS values_json
          FROM means GROUP BY agent_name, model_name, task_source
        ) SELECT c.*, rw.values_json FROM counts c LEFT JOIN rewards rw
          ON rw.agent_name IS c.agent_name AND rw.model_name IS c.model_name AND rw.task_source IS c.task_source
        """,
        [str(job_id)],
    )
    try:
        return {
            JobStats.format_agent_evals_key(
                str(row["agent_name"] or ""),
                str(row["model_name"]) if row["model_name"] else None,
                str(row["task_source"] or "adhoc"),
            ): AgentDatasetStats(
                n_trials=int(row["n_trials"] or 0),
                n_errors=int(row["n_errors"] or 0),
                metrics=[_decode_rewards(row["values_json"])],
            )
            for row in rows
        }
    except (KeyError, ValueError, OverflowError) as exc:
        raise APIError(
            "BadGateway", "Invalid cohort aggregate from rollout server.", 502
        ) from exc


def where(filters: JobFilters, *, jobs: bool = False):
    # The folder viewer groups absent sources under the display name "adhoc".
    # Keep that presentation convention out of the rollout server's API.
    adhoc = not jobs and "adhoc" in filters.source
    predicate, values = predicates(
        filters.model_copy(update={"source": []}) if adhoc else filters,
        "local",
        jobs=jobs,
        public=True,
        job_id=getattr(filters, "job_id", None),
    )
    if adhoc:
        predicate += f" AND coalesce(nullif(r.task_source, ''), 'adhoc') IN ({','.join('?' for _ in filters.source)})"
        values.extend(filters.source)
    return predicate, values


async def task_page(
    source: ViewerSource,
    filters: JobFilters,
    page: int,
    page_size: int,
    sort_by: str = "",
    sort_order: str = "asc",
):
    if (
        type(page) is not int
        or type(page_size) is not int
        or page < 1
        or not 1 <= page_size <= 1000
    ):
        raise APIError("BadRequest", "Invalid page or page size.", 400)
    predicate, values = where(filters)
    predicate += " AND r.is_latest_attempt"
    dimensions = (
        "r.task_digest, r.agent_name, r.model_provider, r.model_name, r.task_source"
    )
    common = f"""WITH selected AS (SELECT r.* FROM rollout r WHERE {predicate}), grouped AS (
      SELECT {dimensions}, min(r.task_name) AS task_name,
      count(*) AS n_trials, sum(r.state = 'finished') AS n_completed,
      sum(EXISTS (SELECT 1 FROM rollout_error e WHERE e.rollout_id = r.id AND NOT e.is_cancellation)) AS n_errors,
      json_group_array(DISTINCT r.error_type) AS exception_types,
      avg((julianday(r.finished_at)-julianday(r.started_at))*86400000) AS avg_duration_ms,
      avg(r.n_input_tokens + r.n_output_tokens) AS avg_tokens,
      avg(r.n_input_tokens - coalesce(r.n_cached_input_tokens, 0)) AS avg_input_tokens, avg(r.n_cached_input_tokens) AS avg_cached_input_tokens,
      avg(r.n_output_tokens) AS avg_output_tokens, avg(r.cost_usd) AS avg_cost_usd
      FROM selected r GROUP BY {dimensions}
    ), reward_means AS (
      SELECT {dimensions}, rr.reward_key, avg(rr.value) AS mean
      FROM selected r JOIN rollout_reward rr ON rr.rollout_id = r.id
      WHERE rr.value {FINITE_RANGE}
      GROUP BY {dimensions}, rr.reward_key HAVING mean {FINITE_RANGE}
    ), rewards AS (
      SELECT task_digest, agent_name, model_provider, model_name, task_source,
      json_group_object(reward_key, mean) AS reward_values,
      max(CASE WHEN reward_key = 'reward' THEN mean END) AS avg_reward
      FROM reward_means GROUP BY task_digest, agent_name, model_provider, model_name, task_source
    ), combined AS (
      SELECT g.*, rw.reward_values, rw.avg_reward
      FROM grouped g LEFT JOIN rewards rw ON rw.task_digest = g.task_digest
      AND rw.agent_name IS g.agent_name AND rw.model_provider IS g.model_provider
      AND rw.model_name IS g.model_name AND rw.task_source IS g.task_source
    )"""
    sort_fields = {
        field: field
        for field in (
            "task_name",
            "agent_name",
            "model_provider",
            "model_name",
            "n_trials",
            "n_errors",
            "avg_reward",
            "avg_duration_ms",
            "avg_input_tokens",
            "avg_cached_input_tokens",
            "avg_output_tokens",
            "avg_cost_usd",
            "exception_types",
        )
    }
    sort_fields["source"] = "task_source"
    sort_fields[""] = "task_name"
    if not isinstance(sort_by, str) or sort_by not in sort_fields:
        raise APIError("BadRequest", "Invalid sort_by.", 400)
    if sort_order not in ("asc", "desc", ""):
        raise APIError("BadRequest", "Invalid sort_order.", 400)
    sort = sort_fields[sort_by]
    direction = "DESC" if sort_order == "desc" else "ASC"
    counts = await sql(
        source, common + " SELECT count(*) AS count FROM combined", values
    )
    try:
        total = int(counts[0]["count"] or 0)
    except (IndexError, KeyError, ValueError, OverflowError) as exc:
        raise APIError(
            "BadGateway", "Invalid task count from rollout server.", 502
        ) from exc
    offset = (page - 1) * page_size
    if offset >= total:
        return [], total
    rows = await sql(
        source,
        common
        + f" SELECT * FROM combined ORDER BY {sort} {direction} NULLS LAST, task_digest, agent_name, model_name LIMIT ? OFFSET ?",
        [*values, page_size, offset],
    )
    return [_decode_task(row) for row in rows], total


def _decode_task(row: dict[str, SqlValue]) -> TaskSummary:
    try:
        item = TaskSummary.model_validate(
            {
                **row,
                "source": row["task_source"],
                "evals": evals_from_rewards(_decode_rewards(row["reward_values"])),
                "exception_types": _decode_error_types(row["exception_types"]),
            }
        )
    except (KeyError, ValidationError) as exc:
        raise APIError(
            "BadGateway", "Invalid task aggregate from rollout server.", 502
        ) from exc
    if item.avg_reward is not None and not math.isfinite(item.avg_reward):
        item.avg_reward = None
    return item
