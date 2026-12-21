from http.client import responses
from unittest.mock import AsyncMock

import httpx
import pytest
from starlette.exceptions import HTTPException
from starlette.responses import Response

from harbor.server import app as app_module
from harbor.server.app import BodyLimitMiddleware, create_app
from harbor.server.relay import PREFIX, Relay

pytestmark = pytest.mark.unit

LIMIT = 8
LIMIT_DETAIL = "Request body exceeds the configured limit."
AUTHORIZATION = ("Authorization", "Bearer test-key")
ORIGIN = "https://harbor.example"


def assert_problem(response, status, tag, detail=None):
    assert response.status_code == status, response.text
    assert response.headers["content-type"] == "application/problem+json"
    problem = response.json()
    assert isinstance(problem["detail"], str) and problem["detail"]
    assert problem == {
        "type": "about:blank",
        "title": responses.get(status, "HTTP Error"),
        "status": status,
        "detail": problem["detail"] if detail is None else detail,
        "_tag": tag,
    }
    if status == 401:
        assert response.headers["www-authenticate"] == "Bearer"


def response_from_send(send):
    start, body = [call.args[0] for call in send.await_args_list]
    assert start["type"] == "http.response.start"
    assert body["type"] == "http.response.body"
    return httpx.Response(
        start["status"], headers=start["headers"], content=body["body"]
    )


@pytest.mark.parametrize("control", [chr(n) for n in (*range(32), 127)])
def test_api_key_rejects_control_characters(tmp_path, control):
    with pytest.raises(ValueError, match="(?i)control"):
        create_app(tmp_path, api_key=f"test{control}key")


@pytest.mark.parametrize("key", ["", "   ", "\t\r\n"])
def test_empty_api_key_preserves_error_message(tmp_path, key):
    with pytest.raises(ValueError, match=r"^The server API key must not be empty\.$"):
        create_app(tmp_path, api_key=key)


def test_environment_api_key_rejects_control_characters(tmp_path, monkeypatch):
    monkeypatch.setenv("HARBOR_API_KEY", "test\nkey")
    with pytest.raises(ValueError, match="(?i)control"):
        create_app(tmp_path)


@pytest.mark.parametrize("max_concurrent", [True, False, 0, -1, 1.0, "1", None])
def test_invalid_max_concurrent(tmp_path, max_concurrent):
    with pytest.raises(ValueError):
        create_app(tmp_path, max_concurrent=max_concurrent, api_key="test-key")


def test_max_concurrent_only_configures_new_service(tmp_path):
    service = create_app(tmp_path, max_concurrent=1, api_key="test-key").state.service
    assert service.max_concurrent == 1
    app = create_app(service=service, max_concurrent=0, api_key="test-key")
    assert app.state.service is service


@pytest.mark.parametrize(
    "lengths,status,tag",
    [
        ([b"9"], 413, "ContentTooLarge"),
        ([b"9", b"9"], 413, "ContentTooLarge"),
        pytest.param([b"9" * 5000], 413, "ContentTooLarge", id="long-decimal"),
        ([b"1", b"2"], 400, "BadRequest"),
        ([b"9", b"8"], 400, "BadRequest"),
        ([b"8", b"9"], 400, "BadRequest"),
        ([b"9", b"invalid"], 400, "BadRequest"),
        ([b"invalid", b"9"], 400, "BadRequest"),
        ([b"-1"], 400, "BadRequest"),
        ([b"+1"], 400, "BadRequest"),
        ([b""], 400, "BadRequest"),
        ([b"1.0"], 400, "BadRequest"),
        ([b"1,1"], 400, "BadRequest"),
        ([b"1 1"], 400, "BadRequest"),
        ([b"\xa01"], 400, "BadRequest"),
        ([b"1\x00"], 400, "BadRequest"),
    ],
)
async def test_content_length_short_circuits_before_app_or_receive(
    monkeypatch, lengths, status, tag
):
    monkeypatch.setattr(app_module, "MAX_REQUEST_BYTES", LIMIT)
    downstream = AsyncMock(side_effect=AssertionError("Downstream app invoked"))
    receive = AsyncMock(side_effect=AssertionError("Request body read"))
    send = AsyncMock()
    scope = {
        "type": "http",
        "path": "/jobs/submit",
        "headers": [(b"content-length", length) for length in lengths],
    }
    await BodyLimitMiddleware(downstream)(scope, receive, send)
    downstream.assert_not_awaited()
    receive.assert_not_awaited()
    assert_problem(
        response_from_send(send), status, tag, LIMIT_DETAIL if status == 413 else None
    )


@pytest.mark.parametrize(
    "lengths,content",
    [
        ([], b"12345678"),
        ([b"0"], b""),
        ([b"8"], b"12345678"),
        ([b"8", b"8"], b"12345678"),
        ([b"08", b" \t8 \t"], b"12345678"),
        pytest.param([b"0" * 5000 + b"8"], b"12345678", id="long-zero-padding"),
    ],
)
async def test_content_length_accepts_exact_limit_and_agreeing_headers(
    monkeypatch, lengths, content
):
    monkeypatch.setattr(app_module, "MAX_REQUEST_BYTES", LIMIT)
    message = {"type": "http.request", "body": content}

    async def downstream(scope, receive, send):
        assert await receive() == message
        await Response(b"accepted")(scope, receive, send)

    receive = AsyncMock(return_value=message)
    send = AsyncMock()
    scope = {
        "type": "http",
        "path": "/jobs/submit",
        "headers": [(b"content-length", length) for length in lengths],
    }
    await BodyLimitMiddleware(downstream)(scope, receive, send)
    receive.assert_awaited_once()
    response = response_from_send(send)
    assert response.status_code == 200
    assert response.content == b"accepted"


@pytest.mark.parametrize("path", ["/jobs/submit", "/mcp"])
@pytest.mark.parametrize("declared_length", [None, "5"])
async def test_streaming_body_limit(tmp_path, monkeypatch, path, declared_length):
    monkeypatch.setattr(app_module, "MAX_REQUEST_BYTES", LIMIT)
    app = create_app(tmp_path, api_key="test-key")
    headers = [
        AUTHORIZATION,
        ("Content-Type", "application/json"),
        ("Accept", "application/json, text/event-stream"),
    ]
    if declared_length is not None:
        headers.append(("Content-Length", declared_length))

    async def body():
        yield b'{"a":'
        yield b'"xxx"}'

    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app), base_url=ORIGIN
        ) as client,
    ):
        response = await client.post(path, content=body(), headers=headers)
    assert_problem(response, 413, "ContentTooLarge", LIMIT_DETAIL)


@pytest.mark.parametrize("response_started", [False, True])
async def test_streaming_body_limit_raw_asgi_response(monkeypatch, response_started):
    monkeypatch.setattr(app_module, "MAX_REQUEST_BYTES", LIMIT)

    async def downstream(scope, receive, send):
        if response_started:
            await send({"type": "http.response.start", "status": 200, "headers": []})
        await receive()
        await receive()

    receive = AsyncMock(
        side_effect=[
            {"type": "http.request", "body": b"12345", "more_body": True},
            {"type": "http.request", "body": b"6789", "more_body": False},
        ]
    )
    send = AsyncMock()
    scope = {"type": "http", "path": "/raw"}
    middleware = BodyLimitMiddleware(downstream)
    if response_started:
        with pytest.raises(HTTPException) as raised:
            await middleware(scope, receive, send)
        assert raised.value.status_code == 413
        assert raised.value.detail == LIMIT_DETAIL
        send.assert_awaited_once_with(
            {"type": "http.response.start", "status": 200, "headers": []}
        )
    else:
        await middleware(scope, receive, send)
        assert_problem(response_from_send(send), 413, "ContentTooLarge", LIMIT_DETAIL)


@pytest.mark.parametrize(
    "scope",
    [
        {
            "type": "http",
            "path": PREFIX + "/request",
            "headers": [(b"content-length", b"9")],
        },
        {"type": "websocket", "path": "/connect", "headers": []},
    ],
)
async def test_body_limit_leaves_other_transports_to_downstream(monkeypatch, scope):
    monkeypatch.setattr(app_module, "MAX_REQUEST_BYTES", LIMIT)
    downstream = AsyncMock()
    receive = AsyncMock()
    send = AsyncMock()
    await BodyLimitMiddleware(downstream)(scope, receive, send)
    downstream.assert_awaited_once_with(scope, receive, send)


async def test_nonstandard_http_exception(tmp_path):
    app = create_app(tmp_path, api_key="test-key")

    @app.get("/nonstandard")
    async def nonstandard():
        raise HTTPException(499, "Nonstandard status", headers={"X-Test": "preserved"})

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app), base_url=ORIGIN
    ) as client:
        response = await client.get("/nonstandard")
    assert_problem(response, 499, "HttpError", "Nonstandard status")
    assert response.headers["x-test"] == "preserved"


@pytest.mark.parametrize("second_origin", [ORIGIN, "https://other.example"])
async def test_rejects_duplicate_origin_headers(tmp_path, second_origin):
    app = create_app(tmp_path, api_key="test-key")
    headers = [AUTHORIZATION, ("Origin", ORIGIN), ("Origin", second_origin)]
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app), base_url=ORIGIN
    ) as client:
        response = await client.get("/agents", headers=headers)
    assert_problem(response, 403, "Forbidden", "Browser origin is not allowed.")


@pytest.mark.parametrize(
    "authorization",
    [
        [],
        [AUTHORIZATION, AUTHORIZATION],
        [AUTHORIZATION, ("Authorization", "Bearer wrong")],
    ],
)
async def test_requires_exactly_one_authorization_header(tmp_path, authorization):
    app = create_app(tmp_path, api_key="test-key")
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app), base_url=ORIGIN
    ) as client:
        response = await client.get("/agents", headers=authorization)
    assert_problem(response, 401, "Unauthorized", "A valid bearer token is required.")


async def test_root_path_does_not_change_same_origin(tmp_path):
    app = create_app(tmp_path, api_key="test-key")
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app, root_path="/harbor"),
        base_url=ORIGIN,
        headers=[AUTHORIZATION],
    ) as client:
        response = await client.get("/harbor/agents", headers={"Origin": ORIGIN})
        assert response.status_code == 200, response.text
        response = await client.get(
            "/harbor/agents", headers={"Origin": ORIGIN + "/harbor"}
        )
    assert_problem(response, 403, "Forbidden", "Browser origin is not allowed.")


def test_relay_proxy_does_not_expose_duplicate_openapi_operations(tmp_path):
    app = create_app(
        tmp_path, api_key="test-key", relay=Relay("http://localhost" + PREFIX)
    )
    paths = app.openapi()["paths"]
    assert PREFIX + "/{path}" not in paths
    ids = [
        operation["operationId"]
        for path in paths.values()
        for operation in path.values()
    ]
    assert len(ids) == len(set(ids))
