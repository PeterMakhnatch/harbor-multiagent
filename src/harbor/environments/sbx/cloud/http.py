"""HTTP contracts, safe retries and redacted diagnostics for Docker Cloud."""

from __future__ import annotations

import asyncio
import json
import logging
import math
import re
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import aclosing, asynccontextmanager
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from time import monotonic
from typing import Any
from urllib.parse import urlsplit
from uuid import uuid4

import httpx
from pydantic import BaseModel, ConfigDict, Field
from tenacity import (
    AsyncRetrying,
    RetryCallState,
    retry_if_exception,
    stop_after_attempt,
    wait_random_exponential,
)

from harbor import __version__

from ..errors import validate_timeout
from ..options import CloudOptions, validate_url

USER_AGENT = f"harbor/{__version__}"
_SEGMENT = re.compile(r"(?!\.{1,2}$)[A-Za-z0-9._~-]+")
_ORIGIN_HEADERS = {"host", "authorization", "proxy-authorization", "cookie"}
SERVICE_CODES = frozenset(
    """unknown canceled cancelled invalidArgument deadlineExceeded notFound
    alreadyExists permissionDenied resourceExhausted failedPrecondition aborted
    outOfRange unimplemented internal unavailable dataLoss unauthenticated""".split()
)


def validate_base_url(address: str) -> str:
    try:
        base = validate_url(address)
        segments = urlsplit(base).path.split("/")[1:]
        if re.search(r"[\x00-\x20\x7f@?#\\%]", address) or not all(
            map(_SEGMENT.fullmatch, segments)
        ):
            raise ValueError
        httpx.URL(base)
    except (ValueError, httpx.InvalidURL):
        raise ValueError("Invalid Sandboxes API base URL (HTTPS required)") from None
    return base


class SandboxEndpoint(BaseModel):
    model_config = ConfigDict(populate_by_name=True, hide_input_in_errors=True)
    uri: str
    sandbox: str
    sandbox_uid: str = Field(alias="sandboxUid")
    credential_audience: str = Field(alias="credentialAudience")
    protocol: str = "http"
    api_version: str = Field(default="v1", alias="apiVersion")


class SandboxCore(BaseModel):
    model_config = ConfigDict(hide_input_in_errors=True)

    status: str
    etag: str
    endpoint: SandboxEndpoint | None = None


class Sandbox(BaseModel):
    model_config = ConfigDict(hide_input_in_errors=True)

    name: str
    uid: str
    core: SandboxCore
    effective_features: dict[str, Any] = Field(
        default_factory=dict, alias="effectiveFeatures"
    )

    @property
    def etag(self) -> str:
        return self.core.etag

    @property
    def effective_timeouts(self) -> dict[str, Any] | None:
        """Keep the server's original timeout metadata in recovery receipts."""
        return self.effective_features.get("timeouts")

    @property
    def expires_at(self) -> datetime | None:
        # Parse on use so malformed expiry cannot prevent recording ownership.
        expiry = self.effective_features.get("timeouts", {}).get("expiresAt")
        if not expiry:
            return None
        try:
            expires = datetime.fromisoformat(expiry)
        except (ValueError, TypeError):
            raise ValueError("Cloud returned an invalid expiry") from None
        if expires.tzinfo is None or expires.utcoffset() is None:
            raise ValueError("Cloud returned an expiry without a timezone")
        return expires


def resource_path(name: str, collection: str) -> str:
    """Only immutable resource names may contribute a URL path segment."""
    prefix = f"{collection}/"
    if collection not in {"sandboxes", "processes"} or not name.startswith(prefix):
        raise ValueError("Invalid Sandboxes API resource name")
    identifier = name[len(prefix) :]
    if not _SEGMENT.fullmatch(identifier):
        raise ValueError(f"Invalid {collection} resource name")
    return f"/v1/{collection}/{identifier}"


class ApiError(RuntimeError):
    """Structured service error; never include response bodies in diagnostics."""

    def __init__(self, response: httpx.Response, body: bytearray | None = None) -> None:
        self.response = response
        self.status = response.status_code
        self.request_id = safe_id(response.headers.get("x-request-id"), response)
        try:
            raw = response.content if body is None else body
            payload = json.loads(raw, parse_constant=_invalid_json_constant)
        except (ValueError, RecursionError, httpx.ResponseNotRead):
            payload = {}
        if not isinstance(payload, dict):
            payload = {}
        code = payload.get("code") if 400 <= self.status < 600 else None
        self.code = code if isinstance(code, str) else "unknown"
        details = payload.get("details", [])
        self.details: list[dict[str, Any]] = (
            [detail for detail in details if isinstance(detail, dict)]
            if isinstance(details, list)
            else []
        )
        # Server messages can reflect command arguments or supplied credentials.
        safe_code = self.code if self.code in SERVICE_CODES else "unknown"
        self.quota_kind: str | None = None
        self.quota_limit: int | None = None
        quota_hint = ""
        message = payload.get("message")
        if (
            self.status == 429
            and self.code == "resourceExhausted"
            and isinstance(message, str)
        ):
            quota = re.match(
                r"Maximum (running|stored) sandboxes quota reached \(([0-9]{1,9})\)",
                message,
            )
            if quota:
                self.quota_kind, limit = quota.groups()
                self.quota_limit = int(limit)
                quota_hint = f"; {self.quota_kind} sandbox quota limit={self.quota_limit}. Free an owned sandbox slot or request a quota increase"
        super().__init__(f"Sandboxes API {safe_code} (HTTP {self.status}){quota_hint}")


class RequestThrottled(ApiError):
    """A lifecycle request rejected by the request limiter, before admission."""


class EndpointCredentialExpired(RuntimeError):
    """Raised locally before dispatch, so renewing and replaying is safe."""


class EndpointClient:
    """Prefix-preserving transport, with no hidden retries or redirects."""

    def __init__(
        self,
        http: httpx.AsyncClient,
        base_url: str,
        *,
        expires_at: datetime | None = None,
        prepare_request: Callable[[httpx.Request], Awaitable[None]] | None = None,
    ) -> None:
        self.http = http
        self.base_url = validate_base_url(base_url)
        if expires_at is not None and expires_at.utcoffset() is None:
            raise ValueError("Endpoint credential expiry must include a timezone")
        self.expires_at = expires_at
        self.prepare_request = prepare_request
        self.http.event_hooks["request"].append(self._mark_dispatch)

    @staticmethod
    async def _mark_dispatch(request: httpx.Request) -> None:
        callback = request.extensions.get("sbx_on_dispatch")
        if callback is not None:
            callback()

    def _url(self, path: str) -> str:
        if not path.startswith("/v1/") or not all(
            map(_SEGMENT.fullmatch, path.split("/")[1:])
        ):
            raise ValueError("Invalid Sandboxes API path")
        if self.expires_at is not None and datetime.now(UTC) >= self.expires_at:
            raise EndpointCredentialExpired(
                "Endpoint credential expired before dispatch"
            )
        return self.base_url + path

    async def _prepare(self, method: str, path: str, **kwargs: Any) -> httpx.Request:
        url = self._url(path)
        try:
            headers = httpx.Headers(kwargs.get("headers"))
            if not _ORIGIN_HEADERS.isdisjoint(headers):
                raise ValueError
            headers["Accept-Encoding"] = "identity"
            kwargs["headers"] = headers
            request = self.http.build_request(method, url, **kwargs)
        except (TypeError, ValueError, httpx.InvalidURL):
            raise ValueError("Invalid Sandboxes API request") from None
        for timeout in request.extensions["timeout"].values():
            validate_timeout(timeout)
        if request.headers["host"] != request.url.netloc.decode("ascii"):
            raise ValueError("Invalid Sandboxes API request host")
        if self.prepare_request is not None:
            await self.prepare_request(request)
        return request

    @staticmethod
    def _check(response: httpx.Response, body: bytearray | None = None) -> None:
        request = response.request
        path = request.url.path
        parent, _, name = path.rpartition("/")
        create_sandbox = request.method == "POST" and path.endswith("/v1/sandboxes")
        delete_sandbox = (
            request.method == "DELETE"
            and parent.endswith("/v1/sandboxes")
            and bool(name)
        )
        create_process = request.method == "POST" and path.endswith("/v1/processes")
        expected = (
            {201, 202}
            if create_sandbox
            else {202, 204}
            if delete_sandbox
            else {201}
            if create_process
            else {200}
        )
        if response.status_code in expected:
            return
        if response.is_success:
            raise ValueError(
                f"Sandboxes API returned unexpected HTTP {response.status_code}"
            )
        mutation = create_sandbox or delete_sandbox
        error = (
            RequestThrottled
            if (
                mutation
                and response.status_code == 429
                and response.headers.get("RateLimit-Policy")
                and response.headers.get("RateLimit")
            )
            else ApiError
        )
        raise error(response, body)

    async def request(
        self,
        method: str,
        path: str,
        *,
        json: Any = None,
        params: Any = None,
        headers: Any = None,
        timeout: float | None = None,
        on_dispatch: Callable[[], None] | None = None,
    ) -> dict[str, Any]:
        kwargs: dict[str, Any] = {"json": json, "params": params, "headers": headers}
        if on_dispatch is not None:
            kwargs["extensions"] = {"sbx_on_dispatch": on_dispatch}
        if timeout is not None:
            kwargs["timeout"] = timeout
        deadline = timeout if timeout is not None else self.http.timeout.read
        # Admission and authentication use the enclosing operation budget, so
        # waiting locally cannot consume the timeout for the network request.
        request = await self._prepare(method, path, **kwargs)
        try:
            async with asyncio.timeout(deadline), self._send(request) as response:
                await response.aread()
        except TimeoutError as error:
            error.args = ("Sandboxes API request deadline expired",)
            error.__cause__ = None
            raise httpx.ReadTimeout(str(error)) from error.with_traceback(None)
        if not response.content:
            if response.status_code == 204:
                return {}
            raise ValueError("Sandboxes API returned an empty response")
        if response.status_code == 204:
            raise ValueError("Sandboxes API returned a body with HTTP 204")
        try:
            payload = response.json(parse_constant=_invalid_json_constant)
        except (ValueError, RecursionError):
            raise ValueError("Sandboxes API returned malformed JSON") from None
        if not isinstance(payload, dict):
            raise ValueError("Sandboxes API returned a non-object response")
        if response.status_code == 202 and not payload:
            raise ValueError("Sandboxes API did not return the accepted resource")
        return payload

    @asynccontextmanager
    async def stream(
        self, method: str, path: str, **kwargs: Any
    ) -> AsyncIterator[httpx.Response]:
        async with self._send(await self._prepare(method, path, **kwargs)) as response:
            yield response

    @asynccontextmanager
    async def _send(self, request: httpx.Request) -> AsyncIterator[httpx.Response]:
        try:
            response = await self.http.send(
                request, stream=True, follow_redirects=False
            )
            async with aclosing(response):
                body = None
                encoding = response.headers.get("content-encoding", "identity").lower()
                if response.status_code >= 400 and encoding == "identity":
                    body = bytearray()
                    async for chunk in response.aiter_bytes(32 * 1024):
                        if len(body) + len(chunk) > 65536:
                            body.clear()
                            break
                        body.extend(chunk)
                self._check(response, body)
                yield response
        except httpx.RequestError as error:
            error.args = ("Sandboxes API transport failed",)
            raise error.with_traceback(None) from None
        except httpx.InvalidURL:
            raise ValueError("Invalid Sandboxes API URL") from None

    async def aclose(self) -> None:
        await self.http.aclose()


def _invalid_json_constant(_: str) -> None:
    raise ValueError("Invalid JSON constant")


def retry_delay(
    state: RetryCallState, fallback: Callable[[RetryCallState], float]
) -> float:
    error = state.outcome.exception() if state.outcome is not None else None
    if not isinstance(error, (httpx.HTTPStatusError, ApiError)):
        return fallback(state)
    value = error.response.headers.get("Retry-After", "")
    try:
        delay = float(value)
    except ValueError:
        try:
            delay = max(
                0.0,
                parsedate_to_datetime(value).timestamp()
                - datetime.now(UTC).timestamp(),
            )
        except (TypeError, ValueError, OverflowError, OSError):
            return fallback(state)
    if math.isfinite(delay) and delay > 3600:
        raise error from None
    return delay if math.isfinite(delay) and delay >= 0 else fallback(state)


def jittered_wait(
    options: CloudOptions, *, floor: float = 0.0
) -> Callable[[RetryCallState], float]:
    jitter = wait_random_exponential(
        multiplier=options.poll_interval, max=options.rpc_timeout
    )

    def wait(state: RetryCallState) -> float:
        delay = jitter(state)
        # Lifecycle and credential callers set a floor to avoid zero-delay loops.
        return max(floor, delay, retry_delay(state, lambda _: delay))

    return wait


def management_retry_stop(
    timeout: float, attempts: int = 3
) -> Callable[[RetryCallState], bool]:
    """Use the remaining budget for confirmed admission throttles only."""
    validate_timeout(timeout)
    if type(attempts) is not int or not 1 <= attempts <= 11:
        raise ValueError("SBX management requests allow 1 to 11 attempts")
    uncertain = False

    def stop(state: RetryCallState) -> bool:
        nonlocal uncertain
        error = state.outcome.exception() if state.outcome is not None else None
        # A later throttle cannot resolve an earlier ambiguous request.
        uncertain |= not rejected_before_admission(error)
        elapsed = max(state.seconds_since_start or 0, state.idle_for)
        return (uncertain and state.attempt_number >= attempts) or (
            elapsed + state.upcoming_sleep > timeout
        )

    return stop


def transient_read(error: BaseException) -> bool:
    return isinstance(error, (httpx.TransportError, TimeoutError)) or (
        isinstance(error, ApiError)
        and error.status not in (400, 401, 403, 404, 409, 412)
        and error.code
        not in {"unauthenticated", "permissionDenied", "dataLoss", "notFound"}
        and (
            error.status in (429, 502, 503, 504)
            or error.code in {"unavailable", "deadlineExceeded"}
        )
    )


def rejected_before_admission(error: BaseException | None) -> bool:
    return (
        isinstance(error, ApiError)
        and error.status == 429
        and error.code in {"resourceExhausted", "unknown"}
        and bool(error.response.headers.get("RateLimit-Policy"))
        and bool(error.response.headers.get("RateLimit"))
    )


async def retry[T](
    options: CloudOptions,
    operation: Callable[[], Awaitable[T]],
    retryable: Callable[[BaseException], bool] = transient_read,
) -> T:
    """Caller supplies the absolute operation deadline, including backoff."""

    # Tenacity does not detect awaitable-returning lambdas as async callables.
    async def attempt() -> T:
        return await operation()

    return await AsyncRetrying(
        retry=retry_if_exception(retryable),
        stop=stop_after_attempt(options.reconnect_attempts + 1),
        wait=jittered_wait(options),
        reraise=True,
    )(attempt)


def safe_id(value: str | None, response: httpx.Response | None = None) -> str | None:
    if not value or not re.fullmatch(r"[A-Za-z0-9._:-]{1,128}", value):
        return None
    if response is not None:
        try:
            token = response.request.headers.get("authorization", "").partition(" ")[2]
        except RuntimeError:
            token = ""
        if token and token in value:
            return None
    return value


def failure_fields(error: BaseException) -> dict[str, object]:
    fields: dict[str, object] = {"error_type": type(error).__name__}
    if isinstance(error, ApiError):
        fields.update(
            status=error.status,
            code=error.code if error.code in SERVICE_CODES else "unknown",
            request_id=error.request_id,
            quota_kind=error.quota_kind,
            quota_limit=error.quota_limit,
        )
    if isinstance(error, BaseExceptionGroup):
        fields["causes"] = [failure_fields(cause) for cause in error.exceptions[:8]]
    return fields


class Diagnostics:
    def __init__(self, logger: logging.Logger | None = None) -> None:
        self.logger = logger or logging.getLogger(__name__)

    def record(self, event: str, **fields: object) -> None:
        record = {"time": datetime.now(UTC).isoformat(), "event": event, **fields}
        self.logger.debug("SBX %s", json.dumps(record, separators=(",", ":")))

    async def request(self, request: httpx.Request) -> None:
        request.extensions["sbx_started"] = monotonic()
        request.extensions["sbx_attempt"] = uuid4().hex

    async def response(self, response: httpx.Response) -> None:
        request = response.request
        # A fixed route category, never arbitrary URL paths or query parameters.
        suffix = request.url.path.rsplit("/", 1)[-1]
        operation = (
            suffix
            if suffix
            in {
                "sandboxes",
                "endpoint-credentials",
                "processes",
                "output",
                "signal",
                "upload",
                "download",
            }
            else "resource"
        )
        self.record(
            "http_response",
            attempt_id=request.extensions.get("sbx_attempt"),
            operation=operation,
            method=request.method,
            status=response.status_code,
            elapsed_sec=monotonic()
            - request.extensions.get("sbx_started", monotonic()),
            request_id=safe_id(response.headers.get("x-request-id"), response),
            trace_id=safe_id(response.headers.get("x-trace-id"), response),
            traceparent=safe_id(response.headers.get("traceparent"), response),
        )

    @asynccontextmanager
    async def operation(self, operation: str) -> AsyncIterator[None]:
        identifier = uuid4().hex
        start = monotonic()
        self.record("operation_started", operation=operation, operation_id=identifier)
        try:
            yield
        except BaseException as error:
            self.record(
                "operation_failed",
                operation=operation,
                operation_id=identifier,
                elapsed_sec=monotonic() - start,
                cancelled=isinstance(error, asyncio.CancelledError),
                **failure_fields(error),
            )
            raise
        else:
            self.record(
                "operation_completed",
                operation=operation,
                operation_id=identifier,
                elapsed_sec=monotonic() - start,
            )
