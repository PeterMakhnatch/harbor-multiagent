import httpx2
import pytest
from fastapi import FastAPI
from fastmcp.exceptions import ToolError
from starlette.responses import PlainTextResponse

from harbor.constants import HARBOR_API_VERSION
from harbor.models.job.config import JobConfig
from harbor.models.trial.config import AgentConfig
from harbor.server.app import create_app
from harbor.server.database import SQLiteDatabase
from harbor.server.mcp import MCPApp, _forward_auth, _public_errors
from harbor.server.models import APIError
from harbor.server.reads import ReadPool
from harbor.server.resolution import relay_agent_config, resolve_config, validate_trials
from tests.unit import test_server
from tests.unit.test_server_mcp import mcp_client

pytestmark = pytest.mark.unit
job_input = test_server.job_input
server = test_server.server


async def test_mcp_forwards_api_version(tmp_path):
    app = create_app(tmp_path)
    versions = []

    @app.middleware("http")
    async def observe(request, call_next):
        if request.url.path == "/query/schema":
            versions.append(request.headers.get("Harbor-API-Version"))
        return await call_next(request)

    async with (
        app.router.lifespan_context(app),
        httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app),
            base_url="http://localhost",
            headers={"Harbor-API-Version": HARBOR_API_VERSION},
        ) as http,
        mcp_client(app, http) as client,
    ):
        assert not (await client.call_tool("query_schema", {})).is_error
    assert versions == [HARBOR_API_VERSION]


async def test_mcp_forwards_version_without_implicit_headers(monkeypatch):
    incoming = {
        "authorization": "Bearer test-key",
        "harbor-api-version": "test-version",
    }
    monkeypatch.setattr(
        "harbor.server.mcp.get_http_headers",
        lambda *, include: {
            key: value for key, value in incoming.items() if key in include
        },
    )
    request = httpx2.Request("GET", "http://localhost/jobs")
    await _forward_auth(request)
    assert request.headers["Harbor-API-Version"] == "test-version"
    assert request.headers["Authorization"] == "Bearer test-key"


async def test_mcp_bounds_multibyte_public_errors():
    prefix = "Upstream failure: " + "界" * 100
    text = prefix + "界" * 65_536 + "end of response"
    with pytest.raises(ToolError) as error:
        await _public_errors(httpx2.Response(502, text=text))
    message = str(error.value)
    assert message.startswith(prefix)
    assert len(message.encode("utf-8")) <= 65_536
    assert "end of response" not in message


async def test_mcp_preserves_small_public_errors():
    text = '{"_tag":"BadRequest","message":"Invalid résumé"}'
    with pytest.raises(ToolError) as error:
        await _public_errors(httpx2.Response(400, text=text))
    assert str(error.value) == text


async def test_mcp_shutdown_after_app_lookup():
    class ShutdownOnLookup(MCPApp):
        def __getattribute__(self, name):
            value = super().__getattribute__(name)
            if name == "mcp_app" and value is not None:
                self.mcp_app = None
            return value

    async def authorize(request):
        return "local"

    app = ShutdownOnLookup(FastAPI(), authorize, tool_names={})
    app.mcp_app = PlainTextResponse("In-flight response")
    async with httpx2.AsyncClient(
        transport=httpx2.ASGITransport(app), base_url="http://localhost"
    ) as client:
        response = await client.get("/mcp")
        assert response.status_code == 200
        assert response.text == "In-flight response"
        with pytest.raises(APIError) as error:
            await client.get("/mcp")
    assert error.value.code == "ServiceUnavailable"
    assert error.value.status_code == 503


async def test_read_pool_shutdown_during_submit(tmp_path, monkeypatch):
    pool = ReadPool(SQLiteDatabase(tmp_path))
    executor = pool.executor
    assert executor is not None
    submit = executor.submit

    def submit_after_shutdown(*args, **kwargs):
        executor.shutdown(wait=True, cancel_futures=True)
        return submit(*args, **kwargs)

    monkeypatch.setattr(executor, "submit", submit_after_shutdown)
    try:
        with pytest.raises(APIError) as error:
            await pool.run(lambda: 1)
        assert error.value.code == "ServiceUnavailable"
        assert error.value.status_code == 503
    finally:
        await pool.close()


async def test_read_pool_preserves_worker_runtime_error(tmp_path):
    pool = ReadPool(SQLiteDatabase(tmp_path))

    def fail():
        raise RuntimeError("Worker failed")

    try:
        with pytest.raises(RuntimeError, match="Worker failed"):
            await pool.run(fail)
        assert await pool.run(lambda: 42) == 42
    finally:
        await pool.close()


@pytest.fixture
def relay_agent():
    return AgentConfig(name="codex", model_name="openai/gpt-5")


@pytest.mark.parametrize(
    "url",
    [
        "",
        "relay.invalid/inference",
        "ftp://relay.invalid/inference",
        "http:///inference",
        "https://:443/inference",
        "https://relay.invalid:invalid/inference",
        "https://relay.invalid:65536/inference",
        "http://[::1/inference",
        "https://relay.invalid/in ference",
        "https://relay.invalid/\u00a0inference",
        " https://relay.invalid/inference",
        "https://relay.invalid/infer\tence",
        "https://relay.invalid/infer\nence",
        "https://relay.invalid/infer\x00ence",
        "https://relay.invalid/infer\x7fence",
        "https://relay.invalid/inference?q=1",
        "https://relay.invalid/inference?",
        "https://relay.invalid/inference#fragment",
        "https://relay.invalid/inference#",
    ],
)
def test_relay_rejects_invalid_urls(relay_agent, url):
    with pytest.raises((ValueError, APIError)):
        relay_agent_config(relay_agent, url, "valid-token")


@pytest.mark.parametrize("token", ["", None, 1, "a\rb", "a\nb", "a\x00b"])
def test_relay_rejects_invalid_tokens(relay_agent, token):
    with pytest.raises((ValueError, APIError)):
        relay_agent_config(relay_agent, "https://relay.invalid/inference", token)


@pytest.mark.parametrize(
    "url",
    [
        "http://localhost:8080/inference",
        "https://relay.invalid/inference/",
        "https://[::1]:443/inference",
    ],
)
def test_relay_accepts_http_and_https(relay_agent, url):
    config = relay_agent_config(relay_agent, url, "valid-token")
    assert config.base_url == url.rstrip("/") + "/v1"
    assert config.model_api_key_name == "HARBOR_MODEL_API_KEY"
    assert config.env[config.model_api_key_name] == "valid-token"
    assert relay_agent.base_url is None


@pytest.mark.parametrize("concurrency", [True, False, 0, -1])
async def test_validate_trials_rejects_invalid_agent_concurrency(
    job_input, concurrency
):
    resolved = await resolve_config(JobConfig.model_validate(job_input))
    trial = resolved.trials[0]
    lock = resolved.lock.trials[0]
    agent = trial.agent.model_copy(update={"n_concurrent": concurrency})
    with pytest.raises(APIError) as error:
        await validate_trials(
            [trial.model_copy(update={"agent": agent})],
            [lock.model_copy(update={"agent": agent})],
        )
    assert error.value.code == "BadRequest"
    assert error.value.status_code == 400


BOOLEAN_FIELDS = [
    ("agents", "n_concurrent"),
    ("retry", "max_retries"),
    ("retry", "min_wait_sec"),
    ("retry", "max_wait_sec"),
    ("retry", "wait_multiplier"),
    ("job", "n_concurrent_trials"),
    ("job", "n_attempts"),
]


@pytest.mark.parametrize("section,field", BOOLEAN_FIELDS)
@pytest.mark.parametrize("value", [True, False])
async def test_resolve_config_rejects_unvalidated_booleans(
    job_input, section, field, value
):
    config = JobConfig.model_validate(job_input)
    if section == "agents":
        config.agents[0] = config.agents[0].model_copy(update={field: value})
    elif section == "retry":
        config.retry = config.retry.model_copy(update={field: value})
    else:
        config = config.model_copy(update={field: value})
    with pytest.raises(APIError) as error:
        await resolve_config(config)
    assert error.value.code == "BadRequest"
    assert error.value.status_code == 400


@pytest.mark.parametrize(
    "updates",
    [
        {"agents": []},
        {"n_attempts": 0},
        {"n_attempts": -1},
        {"n_attempts": 1.0},
        {"n_attempts": "1"},
        {"n_concurrent_trials": 0},
    ],
)
async def test_resolve_config_rejects_invalid_unvalidated_jobs(job_input, updates):
    config = JobConfig.model_validate(job_input).model_copy(update=updates)
    with pytest.raises(APIError) as error:
        await resolve_config(config)
    assert error.value.code == "BadRequest"
    assert error.value.status_code == 400


@pytest.mark.parametrize(
    "updates",
    [
        {"max_retries": -1},
        {"min_wait_sec": -1},
        {"max_wait_sec": -1},
        {"wait_multiplier": -1},
        {"min_wait_sec": float("nan")},
        {"max_wait_sec": float("inf")},
        {"wait_multiplier": float("inf")},
        {"min_wait_sec": 2, "max_wait_sec": 1},
    ],
)
async def test_resolve_config_rejects_invalid_retry_values(job_input, updates):
    config = JobConfig.model_validate(job_input)
    config.retry = config.retry.model_copy(update=updates)
    with pytest.raises(APIError) as error:
        await resolve_config(config)
    assert error.value.code == "BadRequest"
    assert error.value.status_code == 400


@pytest.mark.parametrize("minimum,maximum", [(0, 0), (2.5, 2.5), (0, 2.5)])
async def test_resolve_config_accepts_ordered_retry_times(job_input, minimum, maximum):
    config = JobConfig.model_validate(job_input)
    config.retry = config.retry.model_copy(
        update={"min_wait_sec": minimum, "max_wait_sec": maximum}
    )
    resolved = await resolve_config(config)
    assert resolved.lock.retry.min_wait_sec == minimum
    assert resolved.lock.retry.max_wait_sec == maximum
    assert len(resolved.trials) == job_input["n_attempts"]


@pytest.mark.parametrize("section,field", BOOLEAN_FIELDS)
@pytest.mark.parametrize("value", [True, False])
async def test_submit_json_rejects_booleans(server, job_input, section, field, value):
    _, _, client = server
    if section == "agents":
        job_input["agents"][0][field] = value
    elif section == "retry":
        job_input["retry"] = {field: value}
    else:
        job_input[field] = value
    response = await client.post("/jobs/submit", json={"config": job_input})
    assert response.status_code == 400, response.text
    assert response.json()["_tag"] == "BadRequest"
    response = await client.get("/jobs")
    assert response.status_code == 200
    assert response.json()["items"] == []


@pytest.mark.parametrize(
    "updates",
    [
        {"orchestrator": {"n_concurrent_trials": True}},
        {"orchestrator": {"retry": {"max_retries": True}}},
        {
            "user_agent": {
                "name": "nop",
                "bridge": {"kind": "acp"},
                "n_concurrent": True,
            }
        },
        {"n_attempts": 1.0},
    ],
)
async def test_submit_json_rejects_invalid_numeric_settings(server, job_input, updates):
    _, _, client = server
    job_input.pop("n_concurrent_trials")
    job_input.update(updates)
    response = await client.post("/jobs/submit", json={"config": job_input})
    assert response.status_code == 400, response.text
    assert response.json()["_tag"] == "BadRequest"
