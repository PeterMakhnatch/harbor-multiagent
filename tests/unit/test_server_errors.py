import json
from http import HTTPStatus
from uuid import UUID

import pytest
from fastapi import HTTPException
from fastapi.exceptions import RequestValidationError
from fastapi.testclient import TestClient

from harbor.server.app import create_app
from harbor.server.errors import error_response, validation_error_response
from harbor.server.models import APIError

pytestmark = pytest.mark.unit


@pytest.fixture
def client(tmp_path):
    app = create_app(tmp_path, api_key="test-key")

    @app.get("/fail/{kind}")
    def fail(kind: str):
        if kind == "http":
            raise HTTPException(503, "Try later", headers={"Retry-After": "10"})
        if kind == "api":
            raise APIError(
                "InternalServerError", "private-secret", 500, key="private-secret"
            )
        raise RuntimeError("private-secret")

    with TestClient(
        app,
        headers={"Authorization": "Bearer test-key"},
        raise_server_exceptions=False,
    ) as client:
        yield client


@pytest.mark.parametrize(
    "method,path,status,tag",
    [
        ("GET", f"/jobs/{UUID(int=0)}", 404, "NotFound"),
        ("GET", "/jobs/not-a-uuid", 400, "BadRequest"),
        ("DELETE", "/jobs", 405, "MethodNotAllowed"),
    ],
)
def test_http_errors_use_problem_details(client, method, path, status, tag):
    response = client.request(method, path)
    assert response.status_code == status
    assert response.headers["content-type"] == "application/problem+json"
    assert response.json() == {
        "type": "about:blank",
        "title": HTTPStatus(status).phrase,
        "status": status,
        "detail": response.json()["detail"],
        "_tag": tag,
    }
    assert response.json()["detail"]
    if status == 405:
        assert "GET" in response.headers["allow"]


@pytest.mark.parametrize("path", ["/jobs", "/mcp"])
def test_auth_problem_includes_challenge(client, path):
    response = client.request(
        "POST" if path == "/mcp" else "GET",
        path,
        headers={"Authorization": "Bearer wrong"},
    )
    assert response.status_code == 401
    assert response.headers["www-authenticate"] == "Bearer"
    assert response.headers["content-type"] == "application/problem+json"
    assert response.json()["_tag"] == "Unauthorized"


def test_problem_preserves_http_exception_headers(client):
    response = client.get("/fail/http")
    assert response.status_code == 503
    assert response.headers["retry-after"] == "10"
    assert response.json()["detail"] == "Try later"


@pytest.mark.parametrize("kind", ["api", "unexpected"])
def test_internal_errors_do_not_expose_exception_text(client, kind):
    response = client.get(f"/fail/{kind}")
    assert response.status_code == 500
    assert response.json() == {
        "type": "about:blank",
        "title": "Internal Server Error",
        "status": 500,
        "detail": "An unexpected error occurred",
        "_tag": "InternalServerError",
    }


def test_openapi_describes_problem_details(client):
    responses = client.get("/openapi.json").json()["paths"]["/jobs/submit"]["post"][
        "responses"
    ]
    assert "422" not in responses
    content = responses["default"]["content"]
    assert set(content) == {"application/problem+json"}
    assert set(content["application/problem+json"]["schema"]["properties"]) == {
        "type",
        "title",
        "status",
        "detail",
        "_tag",
    }


@pytest.mark.parametrize("status", [99, 600, 400.0, "400", True, None])
def test_invalid_problem_status_is_rejected(status):
    with pytest.raises(ValueError, match="HTTP status"):
        error_response("Example", "example", status)


@pytest.mark.parametrize("status", [100, 599])
def test_problem_accepts_integer_status_boundaries(status):
    response = error_response("Example", "example", status)
    assert response.status_code == status
    assert json.loads(bytes(response.body))["status"] == status


@pytest.mark.parametrize("status", [502, 503])
def test_problem_preserves_valid_upstream_error_details(status):
    details: dict[str, str | list[str]] = {
        "reason": "Unavailable — réessayer",
        "items": ["one", "two"],
    }
    response = error_response("UpstreamError", "Try again", status, details=details)
    assert json.loads(bytes(response.body)) == {
        "type": "about:blank",
        "title": HTTPStatus(status).phrase,
        "status": status,
        "detail": "Try again",
        "_tag": "UpstreamError",
        **details,
    }


def test_problem_sanitizes_text_and_protects_canonical_fields():
    details = {
        "detail": "ignored",
        "_tag": "ignored",
        "key\x00": "ignored",
        "reason": "first\r\nsecond",
        "items": ["one", "\x7f\x85\ud800"],
    }
    response = error_response("Bad\x00", "Details\x1f", 400, details=details)
    assert json.loads(bytes(response.body)) == {
        "type": "about:blank",
        "title": "Bad Request",
        "status": 400,
        "_tag": "Bad\ufffd",
        "detail": "Details\ufffd",
        "reason": "first\ufffd\ufffdsecond",
        "items": ["one", "\ufffd\ufffd\ufffd"],
    }


def test_problem_filters_invalid_headers_and_preserves_valid_headers():
    response = error_response(
        "ServiceUnavailable",
        "Try later",
        503,
        headers={
            "Retry-After": "10",
            "X-Valid-Name": "café",
            "": "invalid",
            "Invalid Name": "invalid",
            "X-Únicode": "invalid",
            "X-Non-Latin": "例",
            "X-Control": "\x00",
            "X-CR\r": "invalid",
            "X-LF": "a\nb",
            "X-Delete": "\x7f",
            "X-Control-Latin": "\x85",
        },
    )
    assert dict(response.headers) == {
        "retry-after": "10",
        "x-valid-name": "café",
        "content-type": "application/problem+json",
        "content-length": str(len(response.body)),
    }


@pytest.mark.parametrize(
    "headers,challenge",
    [
        ({}, "Bearer"),
        ({"www-authenticate": "Basic realm=example"}, "Basic realm=example"),
        ({"WWW-Authenticate": "例"}, "Bearer"),
        ({"WWW-Authenticate": " "}, "Bearer"),
    ],
)
def test_problem_authentication_header_fallback(headers, challenge):
    response = error_response("Unauthorized", "Sign in", 401, headers=headers)
    assert response.headers.getlist("www-authenticate") == [challenge]


def test_validation_problem_preserves_small_errors():
    error = RequestValidationError(
        [
            {"loc": ("body", "items", 3), "msg": "Field required"},
            {"loc": ("query", "name"), "msg": "Invalid name"},
        ]
    )
    response = validation_error_response(error)
    assert response.status_code == 400
    assert json.loads(bytes(response.body))["detail"] == (
        "body.items.3: Field required; query.name: Invalid name"
    )


def test_validation_problem_limits_count():
    error = RequestValidationError(
        [{"loc": ("body", i), "msg": "Invalid"} for i in range(100)]
    )
    detail = json.loads(bytes(validation_error_response(error).body))["detail"]
    assert detail.startswith("body.0: Invalid")
    assert "body.99: Invalid" not in detail
    assert detail.count("Invalid") <= 20
    assert detail.endswith("…")


def test_validation_problem_limits_location_and_message_before_joining():
    error = RequestValidationError(
        [
            {
                "loc": ("body", "a" * 10000, *("deep",) * 10000),
                "msg": "b" * 10000,
            }
        ]
    )
    detail = json.loads(bytes(validation_error_response(error).body))["detail"]
    location, message = detail.split(": ", 1)
    assert location.startswith("body.a")
    assert len(location.split(".")) <= 9
    assert 0 < location.count("a") <= 128
    assert location.endswith("…")
    assert message.startswith("b")
    assert len(message) <= 512
    assert message.endswith("…")


def test_validation_problem_limits_aggregate_detail():
    error = RequestValidationError(
        [{"loc": ("body", i), "msg": "Invalid " * 1000} for i in range(100)]
    )
    detail = json.loads(bytes(validation_error_response(error).body))["detail"]
    assert detail.startswith("body.0: Invalid")
    assert len(detail) <= 4096
    assert detail.endswith("…")
