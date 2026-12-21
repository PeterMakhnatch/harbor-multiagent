import json
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import UUID

import pytest
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.testclient import TestClient

from harbor.viewer.gateway import register_source_endpoints
from harbor.viewer.sources.base import ViewerSource

RESOURCE_ID = str(UUID(int=1))
KEY_PATHS = ["/api/source/jobs", f"/api/source/rollouts/{RESOURCE_ID}/retry"]
DOWNLOAD_HEADERS = ["range", "if-range", "if-none-match", "if-modified-since"]
CONTROLS = ["\x00", "\t", "\x1f", "\x7f"]


@pytest.fixture
def gateway():
    source = Mock(spec=ViewerSource)
    app = FastAPI()
    register_source_endpoints(app, source)
    with TestClient(app) as client:
        yield client, source


@pytest.mark.parametrize(
    "scope",
    [{}, {"route": SimpleNamespace()}],
)
async def test_validation_handler_falls_back_without_source_route(gateway, scope):
    client, _ = gateway
    request = Request({"type": "http", **scope})
    error = RequestValidationError(
        [{"type": "missing", "loc": ("query", "value"), "msg": "Field required"}]
    )
    handler = client.app.exception_handlers[RequestValidationError]
    response = await handler(request, error)
    assert response.status_code == 422
    assert json.loads(response.body)["detail"][0]["loc"] == ["query", "value"]


def assert_invalid(response, method="GET"):
    assert response.status_code == 400
    assert response.headers["content-type"] == "application/problem+json"
    if method != "HEAD":
        problem = response.json()
        assert problem["_tag"] == "invalid_input"
        assert "marker" not in problem["detail"]


@pytest.mark.parametrize("method", ["GET", "HEAD"])
@pytest.mark.parametrize("control", CONTROLS)
def test_download_rejects_control_characters_in_uri(gateway, method, control):
    client, source = gateway
    response = client.request(
        method, "/api/source/download", params={"uri": f"marker{control}"}
    )
    assert_invalid(response, method)
    source.download.assert_not_awaited()


@pytest.mark.parametrize("method", ["GET", "HEAD"])
@pytest.mark.parametrize("header", DOWNLOAD_HEADERS)
def test_download_rejects_control_characters_in_forwarded_headers(
    gateway, method, header
):
    client, source = gateway
    response = client.request(
        method,
        "/api/source/download",
        params={"uri": "file:///artifact"},
        headers={header: "marker\x7f"},
    )
    assert_invalid(response, method)
    source.download.assert_not_awaited()


@pytest.mark.parametrize("control", CONTROLS)
def test_schema_rejects_control_characters_in_view(gateway, control):
    client, source = gateway
    response = client.get(
        "/api/source/query/schema", params={"view": f"marker{control}"}
    )
    assert_invalid(response)
    source.read.assert_not_awaited()


@pytest.mark.parametrize("path", KEY_PATHS)
@pytest.mark.parametrize("control", CONTROLS)
def test_idempotency_key_rejects_control_characters(gateway, path, control):
    client, source = gateway
    response = client.post(
        path, json={}, headers={"Idempotency-Key": f"marker{control}"}
    )
    assert_invalid(response, "POST")
    source.submit.assert_not_awaited()
    source.control.assert_not_awaited()
