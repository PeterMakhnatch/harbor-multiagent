import sqlite3
from contextlib import closing
from unittest.mock import AsyncMock
from uuid import UUID

import pytest

from harbor.server.models import APIError, JobFilters, QueryRequest
from harbor.server.query import execute
from harbor.server.schema import SCHEMA, VIEWS
from harbor.viewer.queries import cohort_evals, sql, task_page
from harbor.viewer.sources.base import ViewerSource


JOB_ID = UUID(int=1)
NONFINITE_REWARDS = (
    '{"reward":NaN,"plus":Infinity,"minus":-Infinity,"overflow":1e999,'
    '"missing":null,"zero":0,"valid":-2.5}'
)


def result_source(*batches):
    source = AsyncMock(spec=ViewerSource)
    source.read.side_effect = [{"results": [{"rows": rows}]} for rows in batches]
    return source


def cohort_source(values_json):
    return result_source(
        [
            {
                "agent_name": "nop",
                "model_name": None,
                "task_source": None,
                "n_trials": 1,
                "n_errors": 0,
                "values_json": values_json,
            }
        ]
    )


def task_source(**overrides):
    return result_source(
        [{"count": 1}],
        [
            {
                "task_name": "task",
                "task_source": None,
                "reward_values": None,
                "exception_types": "[null]",
                "avg_reward": None,
                **overrides,
            }
        ],
    )


@pytest.mark.asyncio
async def test_sql_empty_response_is_bad_gateway():
    source = AsyncMock(spec=ViewerSource)
    source.read.return_value = {"results": []}
    with pytest.raises(APIError) as caught:
        await sql(source, "SELECT 1")
    assert caught.value.code == "BadGateway"
    assert caught.value.status_code == 502
    assert caught.value.message == "Rollout server returned an empty query response."


@pytest.mark.asyncio
async def test_sql_empty_rows_are_valid():
    assert await sql(result_source([]), "SELECT 1 WHERE 0") == []


@pytest.mark.asyncio
async def test_sql_invalid_response_is_bad_gateway():
    source = AsyncMock(spec=ViewerSource)
    source.read.return_value = {"results": [{"rows": None}]}
    with pytest.raises(APIError) as caught:
        await sql(source, "SELECT 1")
    assert (caught.value.code, caught.value.status_code) == ("BadGateway", 502)


@pytest.mark.asyncio
@pytest.mark.parametrize("malformed", ["{", "[]", '"string"', "null", "", 0])
async def test_invalid_reward_aggregate_is_bad_gateway(malformed):
    with pytest.raises(APIError) as caught:
        await cohort_evals(cohort_source(malformed), JOB_ID)
    assert (caught.value.code, caught.value.status_code) == ("BadGateway", 502)
    with pytest.raises(APIError) as caught:
        await task_page(task_source(reward_values=malformed), JobFilters(), 1, 1)
    assert (caught.value.code, caught.value.status_code) == ("BadGateway", 502)


@pytest.mark.asyncio
@pytest.mark.parametrize("malformed", ["[", "{}", "[1]", "null", "", None])
async def test_invalid_exception_type_aggregate_is_bad_gateway(malformed):
    with pytest.raises(APIError) as caught:
        await task_page(task_source(exception_types=malformed), JobFilters(), 1, 1)
    assert (caught.value.code, caught.value.status_code) == ("BadGateway", 502)


@pytest.mark.asyncio
async def test_cohort_decoder_omits_nonfinite_and_null_rewards():
    evals = await cohort_evals(cohort_source(NONFINITE_REWARDS), JOB_ID)
    assert evals["nop__adhoc"].metrics == [{"zero": 0, "valid": -2.5}]
    no_data = await cohort_evals(cohort_source(None), JOB_ID)
    assert no_data["nop__adhoc"].metrics == [{}]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("scalar", "expected"),
    [
        (float("nan"), None),
        (float("inf"), None),
        (-float("inf"), None),
        (None, None),
        (0, 0),
        (-2.5, -2.5),
    ],
)
async def test_task_decoder_omits_nonfinite_rewards_and_sanitizes_scalar(
    scalar, expected
):
    source = task_source(
        reward_values=NONFINITE_REWARDS,
        avg_reward=scalar,
        exception_types='[null,"VerifierError"]',
    )
    items, total = await task_page(source, JobFilters(), 1, 1)
    assert total == 1
    item = items[0]
    assert item.avg_reward == expected
    assert item.exception_types == ["VerifierError"]
    assert set(item.evals) == {"zero", "valid"}
    assert item.evals["zero"].metrics == [{"zero": 0}]
    assert item.evals["valid"].metrics == [{"valid": -2.5}]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("page", "page_size", "sort_by", "sort_order"),
    [
        (0, 1, "", "asc"),
        (-1, 1, "", "asc"),
        (1, 0, "", "asc"),
        (1, 1001, "", "asc"),
        (None, 1, "", "asc"),
        (True, 1, "", "asc"),
        (1, 1.5, "", "asc"),
        (1, 1, [], "asc"),
        (1, 1, "unknown", "asc"),
        (1, 1, "task_name", "ASC"),
        (1, 1, "task_name", "unknown"),
    ],
)
async def test_invalid_task_page_arguments(page, page_size, sort_by, sort_order):
    source = AsyncMock(spec=ViewerSource)
    with pytest.raises(APIError) as caught:
        await task_page(source, JobFilters(), page, page_size, sort_by, sort_order)
    assert (caught.value.code, caught.value.status_code) == ("BadRequest", 400)
    source.read.assert_not_called()


@pytest.fixture
def sqlite_source(tmp_path):
    path = tmp_path / "query.sqlite3"
    trials = [
        ("mixed", "zeta", '{"reward":0,"accuracy":0,"other":null}'),
        ("mixed", "zeta", '{"reward":2,"accuracy":4,"zero":0,"large":1e308}'),
        ("mixed", "zeta", '{"reward":1e999,"accuracy":-1e999,"bad":1e999}'),
        ("mixed", "zeta", '{"reward":-1e999,"accuracy":null}'),
        ("zero", "beta", '{"reward":0}'),
        ("empty", "alpha", '{"reward":1e999}'),
        ("empty", "alpha", '{"reward":null}'),
        ("missing", "alpha", None),
    ]
    with closing(sqlite3.connect(path)) as db, db:
        db.executescript(SCHEMA + VIEWS)
        db.execute(
            """INSERT INTO internal_job
            (id, owner_id, name, config, concurrency, retry_policy, lock_uri, updated_at)
            VALUES (?, 'local', 'test', '{}', 1, '{}', 'file:///job', '2026-01-01')""",
            (str(JOB_ID),),
        )
        for index, (task, source, rewards) in enumerate(trials):
            request_id, rollout_id = f"request-{index}", f"rollout-{index}"
            db.execute(
                """INSERT INTO internal_rollout_request
                (id, job_id, config, lock, latest_rollout_id)
                VALUES (?, ?, '{}', '{}', ?)""",
                (request_id, str(JOB_ID), rollout_id),
            )
            db.execute(
                """INSERT INTO internal_rollout
                (id, owner_id, job_id, name, state, rollout_request_id, uri,
                 updated_at, task_name, task_digest, task_source, agent_name,
                 environment_type, reward_valid, rewards)
                VALUES (?, 'local', ?, ?, 'finished', ?, 'file:///rollout',
                        '2026-01-01', ?, ?, ?, 'nop', 'docker', 1, ?)""",
                (
                    rollout_id,
                    str(JOB_ID),
                    rollout_id,
                    request_id,
                    task,
                    task,
                    source,
                    rewards,
                ),
            )

    async def read(operation, parameters):
        assert operation == "query"
        statements = QueryRequest.model_validate(parameters["statements"]).statements
        return execute(path, "local", statements)

    result = AsyncMock(spec=ViewerSource)
    result.read.side_effect = read
    return result


@pytest.mark.asyncio
async def test_reward_sql_aggregates_only_finite_values(sqlite_source):
    expected = {"reward": 1.0, "accuracy": 2.0, "zero": 0.0, "large": 1e308}
    cohorts = await cohort_evals(sqlite_source, JOB_ID)
    mixed = cohorts["nop__zeta"]
    assert mixed.n_trials == 4
    assert mixed.metrics == [expected]
    assert cohorts["nop__alpha"].metrics == [{}]
    assert cohorts["nop__alpha"].n_trials == 3
    assert cohorts["nop__beta"].metrics == [{"reward": 0}]

    items, total = await task_page(
        sqlite_source, JobFilters(), 1, 1000, "avg_reward", "desc"
    )
    assert total == 4
    assert [item.task_name for item in items[:2]] == ["mixed", "zero"]
    mixed, zero, *no_data = items
    assert mixed.avg_reward == 1.0
    assert mixed.n_trials == 4
    assert {
        key: value.metrics[0][key] for key, value in mixed.evals.items()
    } == expected
    assert zero.avg_reward == 0
    assert zero.evals["reward"].metrics == [{"reward": 0}]
    assert {item.task_name for item in no_data} == {"empty", "missing"}
    assert all(item.avg_reward is None and not item.evals for item in no_data)


@pytest.mark.asyncio
async def test_task_page_default_sort_and_source_alias(sqlite_source):
    items, total = await task_page(sqlite_source, JobFilters(), 1, 1000, "", "")
    assert total == 4
    assert [item.task_name for item in items] == ["empty", "missing", "mixed", "zero"]
    items, total = await task_page(sqlite_source, JobFilters(), 2, 1, "source", "desc")
    assert total == 4
    assert len(items) == 1
    assert items[0].task_name == "zero"
    items, total = await task_page(sqlite_source, JobFilters(), 2**63, 1000)
    assert items == []
    assert total == 4
