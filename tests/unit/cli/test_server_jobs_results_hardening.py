from io import StringIO
from unittest.mock import AsyncMock, Mock
from uuid import UUID

import httpx
import pytest
import typer
from rich.console import Console

from harbor.cli import server_jobs
from harbor.cli.serve import serve_command
from harbor.cli.server_results import group_results
from harbor.client import AsyncHarbor, AsyncJobs
from harbor.models.job.config import JobConfig
from harbor.server.models import JobResponse, QueryResponse, QueryRows
from tests.unit.cli.test_server_jobs import job_status, mock_server, rollout_status


@pytest.fixture
def grouped_rows():
    dimensions = {
        "source": "dataset",
        "agent": "agent",
        "model": "model",
        "effort": None,
        "options": "{}",
    }
    return [
        {**dimensions, "total": 2},
        {**dimensions, "reward_key": "reward", "scored": 1, "mean": 0.5},
    ]


def grouped_response(rows):
    # Bypass schema validation to exercise the grouping guards themselves.
    return QueryResponse.model_construct(
        results=[QueryRows.model_construct(rows=[row]) for row in rows]
    )


@pytest.mark.parametrize("row_index", [0, 1])
@pytest.mark.parametrize("dimension", ["source", "agent", "model", "effort", "options"])
def test_group_results_rejects_missing_dimensions(grouped_rows, row_index, dimension):
    del grouped_rows[row_index][dimension]
    with pytest.raises(ValueError, match="Grouped results are unavailable"):
        group_results(grouped_response(grouped_rows))


@pytest.mark.parametrize(
    "row_index, key", [(0, "total"), (1, "scored"), (1, "mean"), (1, "reward_key")]
)
def test_group_results_rejects_missing_measures(grouped_rows, row_index, key):
    del grouped_rows[row_index][key]
    with pytest.raises(ValueError, match="Grouped results are unavailable"):
        group_results(grouped_response(grouped_rows))


@pytest.mark.parametrize("row_index", [0, 1])
@pytest.mark.parametrize(
    "options", [None, "", "{", "[NaN]", "Infinity", 1, 0.5, True, {}]
)
def test_group_results_rejects_invalid_options(grouped_rows, row_index, options):
    grouped_rows[row_index]["options"] = options
    with pytest.raises(ValueError, match="Grouped results are unavailable"):
        group_results(grouped_response(grouped_rows))


def test_group_results_rejects_orphan_score(grouped_rows):
    grouped_rows[1]["model"] = "another-model"
    with pytest.raises(ValueError, match="Grouped results are unavailable"):
        group_results(grouped_response(grouped_rows))


@pytest.mark.parametrize("row_index, key", [(0, "total"), (1, "scored")])
@pytest.mark.parametrize(
    "count", [True, False, -1, 1.0, 0.5, "2", float("nan"), float("inf"), -float("inf")]
)
def test_group_results_rejects_invalid_counts(grouped_rows, row_index, key, count):
    grouped_rows[row_index][key] = count
    with pytest.raises(ValueError, match="Grouped results are unavailable"):
        group_results(grouped_response(grouped_rows))


@pytest.mark.parametrize(
    "mean", [True, False, "0.5", float("nan"), float("inf"), -float("inf")]
)
def test_group_results_rejects_invalid_means(grouped_rows, mean):
    grouped_rows[1]["mean"] = mean
    with pytest.raises(ValueError, match="Grouped results are unavailable"):
        group_results(grouped_response(grouped_rows))


@pytest.mark.parametrize("reward_key", [None, "", 1, False])
def test_group_results_rejects_invalid_reward_key(grouped_rows, reward_key):
    grouped_rows[1]["reward_key"] = reward_key
    with pytest.raises(ValueError, match="Grouped results are unavailable"):
        group_results(grouped_response(grouped_rows))


@pytest.mark.parametrize(
    "total, scored, mean", [(None, None, None), (2, 1, -1), (2, 1, -0.5)]
)
def test_group_results_accepts_null_aggregates_and_finite_means(
    grouped_rows, total, scored, mean
):
    grouped_rows[0]["total"] = total
    grouped_rows[1].update(scored=scored, mean=mean)
    (group,) = group_results(grouped_response(grouped_rows))
    assert group.total == (total or 0)
    assert group.rewards["reward"].count == (scored or 0)
    assert group.rewards["reward"].mean == mean


async def active_rollouts_for_pages(monkeypatch, pages, requests):
    monkeypatch.setattr(server_jobs, "MAX_PAGE_SIZE", 2)
    responses = iter(pages)

    def handle(request):
        requests.append(request)
        return httpx.Response(200, json={"results": next(responses)})

    data = job_status("running")
    data["job"]["rollouts"] = {"n_total": 5, "n_running": 5}
    async with AsyncHarbor(
        "http://localhost:8000",
        http_client=httpx.AsyncClient(transport=httpx.MockTransport(handle)),
    ) as client:
        return await server_jobs._active_rollouts(
            client, JobResponse.model_validate(data).job
        )


def rollout_page(*ids):
    return [{"rows": [rollout_status(rollout_id) for rollout_id in ids]}]


@pytest.mark.parametrize("result_count", [0, 2])
async def test_active_rollouts_rejects_wrong_result_count(monkeypatch, result_count):
    requests = []
    with pytest.raises(ValueError):
        await active_rollouts_for_pages(
            monkeypatch, [rollout_page() * result_count], requests
        )
    assert len(requests) == 1


async def test_active_rollouts_rejects_oversized_page(monkeypatch):
    requests = []
    with pytest.raises(ValueError):
        await active_rollouts_for_pages(monkeypatch, [rollout_page(1, 2, 3)], requests)
    assert len(requests) == 1


@pytest.mark.parametrize(
    "pages",
    [
        [(3, 4), (1, 2)],
        [(1, 2), (1, 2)],
        [(1, 2), (2, 3)],
        [(1, 2), (1,)],
    ],
    ids=[
        "backward-cursor",
        "equal-cursor",
        "duplicate-with-progress",
        "final-duplicate",
    ],
)
async def test_active_rollouts_rejects_invalid_pagination(monkeypatch, pages):
    requests = []
    with pytest.raises(
        ValueError, match=r"^Active rollouts pagination did not advance\.$"
    ):
        await active_rollouts_for_pages(
            monkeypatch, [rollout_page(*ids) for ids in pages], requests
        )
    assert len(requests) == 2


@pytest.mark.parametrize("complete", [False, True])
async def test_active_rollouts_page_cap(monkeypatch, complete):
    monkeypatch.setattr(server_jobs, "MAX_ACTIVE_ROLLOUT_PAGES", 2)
    requests = []
    pages = [rollout_page(1, 2), rollout_page(3) if complete else rollout_page(3, 4)]
    if complete:
        rollouts = await active_rollouts_for_pages(monkeypatch, pages, requests)
        assert [rollout.id for rollout in rollouts] == [UUID(int=i) for i in (1, 2, 3)]
    else:
        with pytest.raises(ValueError):
            await active_rollouts_for_pages(monkeypatch, pages, requests)
    assert len(requests) == 2


@pytest.mark.parametrize("attached_request", [False, True])
async def test_run_server_job_submit_error_without_idempotency_key(
    monkeypatch, attached_request
):
    request = (
        httpx.Request("POST", "https://harbor.example/jobs/submit")
        if attached_request
        else None
    )
    error = httpx.ReadTimeout("timeout", request=request)
    # HTTPX's transport normally attaches the request to an exception.
    submit = AsyncMock(side_effect=error)
    monkeypatch.setattr(AsyncJobs, "submit", submit)
    requests, clients = mock_server(
        monkeypatch, lambda _: pytest.fail("unexpected request")
    )

    with pytest.raises(
        ValueError, match="Submission may have been accepted"
    ) as exc_info:
        await server_jobs.run_server_job(
            JobConfig(job_name="example"),
            server="https://harbor.example",
            watch=False,
            console=Console(file=StringIO()),
        )

    assert exc_info.value.__cause__ is error
    assert "Idempotency-Key" not in str(exc_info.value)
    submit.assert_awaited_once()
    assert not requests
    assert clients and all(client.is_closed for client in clients)


@pytest.mark.parametrize("host", ["127.0.0.1", "::1", "localhost", "0.0.0.0"])
@pytest.mark.parametrize("api_key", ["   ", "\t\n"])
def test_serve_rejects_whitespace_only_api_key(monkeypatch, tmp_path, api_key, host):
    monkeypatch.setenv("HARBOR_API_KEY", api_key)
    create_app = Mock()
    run = Mock()
    monkeypatch.setattr("harbor.server.app.create_app", create_app)
    monkeypatch.setattr("uvicorn.run", run)

    with pytest.raises(
        typer.BadParameter, match=r"^HARBOR_API_KEY must not be empty\.$"
    ):
        serve_command(
            host=host, port=8000, data_dir=tmp_path, max_concurrent=1, relay_url=None
        )
    create_app.assert_not_called()
    run.assert_not_called()
