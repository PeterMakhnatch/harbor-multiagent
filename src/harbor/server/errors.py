import re
from collections.abc import Mapping
from http.client import responses

from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from harbor.server.models import ProblemDetails
from harbor.server.telemetry import record_error

PROBLEM_JSON = "application/problem+json"
PROBLEM_RESPONSE = {
    "description": "Request failed (RFC 9457).",
    "content": {PROBLEM_JSON: {"schema": ProblemDetails.model_json_schema()}},
}

_UNSAFE_TEXT = re.compile(r"[\x00-\x1f\x7f-\x9f\ud800-\udfff]")
_HEADER_NAME = re.compile(r"[!#$%&'*+\-.^_`|~0-9A-Za-z]+")
_HEADER_VALUE = re.compile(r"[\x20-\x7e\xa0-\xff]*")
_MAX_VALIDATION_ERRORS = 20
_MAX_VALIDATION_DETAIL = 4096


def _safe_text(value: str) -> str:
    return _UNSAFE_TEXT.sub("\ufffd", value)


def _short_text(value: str, limit: int) -> str:
    if len(value) > limit:
        return value[: limit - 1] + "…"
    return value


def _safe_details(details: dict[str, str | list[str]]) -> dict[str, str | list[str]]:
    return {
        key: _safe_text(value)
        if isinstance(value, str)
        else [_safe_text(item) for item in value]
        for key, value in details.items()
        if not _UNSAFE_TEXT.search(key)
    }


def _safe_headers(headers: Mapping[str, str]) -> dict[str, str]:
    return {
        name.lower(): value
        for name, value in headers.items()
        if isinstance(name, str)
        and isinstance(value, str)
        and _HEADER_NAME.fullmatch(name)
        and _HEADER_VALUE.fullmatch(value)
    }


def _validation_location(location: tuple[str | int, ...]) -> str:
    parts = []
    for part in location[:8]:
        if isinstance(part, str):
            parts.append(_short_text(part, 128))
        elif isinstance(part, int) and part.bit_length() <= 64:
            parts.append(str(part))
        else:
            parts.append("…")
    if len(location) > 8:
        parts.append("…")
    return ".".join(parts)


def validation_error_response(error: RequestValidationError) -> JSONResponse:
    errors = error.errors()
    items = [
        f"{_validation_location(item['loc'])}: {_short_text(item['msg'], 512)}"
        for item in errors[:_MAX_VALIDATION_ERRORS]
    ]
    if len(errors) > _MAX_VALIDATION_ERRORS:
        items.append("…")
    message = _short_text("; ".join(items), _MAX_VALIDATION_DETAIL)
    return error_response("BadRequest", message, 400)


def error_response(
    code: str,
    message: str,
    status: int,
    *,
    details: dict[str, str | list[str]] | None = None,
    headers: Mapping[str, str] | None = None,
) -> JSONResponse:
    if not isinstance(status, int) or not 100 <= status <= 599:
        raise ValueError("HTTP status must be an integer from 100 to 599.")
    if status == 500:
        code, message = "InternalServerError", "An unexpected error occurred"
        details = None
    safe_headers = _safe_headers(headers or {})
    if status == 401 and not safe_headers.get("www-authenticate", "").strip():
        safe_headers["www-authenticate"] = "Bearer"
    problem = ProblemDetails.model_validate(
        {
            **_safe_details(details or {}),
            "type": "about:blank",
            "title": responses.get(status, "HTTP Error"),
            "status": status,
            "detail": _safe_text(message),
            "_tag": _safe_text(code),
        }
    )
    record_error(problem.tag)
    return JSONResponse(
        status_code=status,
        content=problem.model_dump(by_alias=True),
        media_type=PROBLEM_JSON,
        headers=safe_headers,
    )
