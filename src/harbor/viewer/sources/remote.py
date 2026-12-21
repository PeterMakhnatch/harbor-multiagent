"""Forward reads to a local or hosted rollout API without local persistence."""

import math
import re
from collections.abc import AsyncIterator
from contextlib import AsyncExitStack, asynccontextmanager
from typing import Any, Literal, override
from unicodedata import category
from urllib.parse import urlsplit
from uuid import UUID

import httpx
from pydantic import BaseModel, Field, ValidationError
from starlette.responses import Response, StreamingResponse
from starlette.types import Receive, Scope, Send

from harbor.client import APIError, AsyncHarbor, _check_response
from harbor.db.types import PublicJobVisibility
from harbor.server.models import (
    JobFilterValuesRequest,
    JobResponse,
    ListJobsRequest,
    ListRolloutsRequest,
    QueryRequest,
    Request,
    RolloutFilterValuesRequest,
    RolloutResponse,
    UploadJobResponse,
)
from harbor.viewer.sources.base import Operation

_DOWNLOAD_HEADERS = {
    "content-type",
    "content-encoding",
    "content-length",
    "content-range",
    "content-disposition",
    "accept-ranges",
    "etag",
    "last-modified",
    "cache-control",
    "x-content-type-options",
}
_REQUEST_HEADERS = {"range", "if-range", "if-none-match", "if-modified-since"}
_MAX_ARTIFACT_BYTES = 32 * 1024 * 1024


class _SchemaParameters(Request):
    view: str | None = Field(default=None, max_length=100)


def _validate_configuration(url: str, api_key: str) -> None:
    if not isinstance(api_key, str) or (
        api_key != ""
        and (
            not api_key.strip()
            or api_key != api_key.strip()
            or not api_key.isascii()
            or any(category(char) == "Cc" for char in api_key)
        )
    ):
        raise APIError(
            "BadRequest",
            "Use a valid ASCII rollout API key without surrounding whitespace or control characters.",
            400,
        )
    try:
        if (
            not isinstance(url, str)
            or not url
            or any(char.isspace() or category(char) == "Cc" for char in url)
        ):
            raise ValueError
        parsed = urlsplit(url)
        if (
            parsed.scheme not in {"http", "https"}
            or not parsed.hostname
            or parsed.username is not None
            or parsed.password is not None
            or "?" in url
            or "#" in url
            or parsed.port == 0
        ):
            raise ValueError
        httpx.URL(url)
    except (ValueError, httpx.InvalidURL):
        raise APIError(
            "BadRequest",
            "Use a valid HTTP(S) rollout server URL without credentials, query, or fragment.",
            400,
        ) from None


def _read_parameters(
    operation: Operation, parameters: dict[str, Any]
) -> dict[str, Any]:
    if not isinstance(parameters, dict):
        raise APIError("BadRequest", "Invalid viewer read parameters.", 400)
    try:
        model: type[BaseModel]
        match operation:
            case "jobs":
                model = ListJobsRequest
            case "rollouts":
                model = ListRolloutsRequest
            case "job_filters":
                model = JobFilterValuesRequest
            case "rollout_filters":
                model = RolloutFilterValuesRequest
            case "schema":
                model = _SchemaParameters
            case "job" | "rollout":
                if parameters.keys() != {"id"} or not isinstance(
                    parameters["id"], (str, UUID)
                ):
                    raise ValueError
                return {"id": UUID(str(parameters["id"]))}
            case "query":
                if parameters.keys() != {"statements"}:
                    raise ValueError
                query = QueryRequest.model_validate(parameters["statements"])
                for statement in query.statements:
                    values = statement.parameters
                    scalar_values = (
                        values.values() if isinstance(values, dict) else values
                    )
                    if any(
                        isinstance(value, float) and not math.isfinite(value)
                        for value in scalar_values
                    ):
                        raise ValueError
                return {"statements": query.root}
            case _:
                raise APIError("BadRequest", "Unknown viewer operation.", 400)
        return model.model_validate(parameters).model_dump(
            mode="python", exclude_unset=True
        )
    except (ValueError, TypeError):
        raise APIError("BadRequest", "Invalid viewer read parameters.", 400) from None


def _safe_header_value(value: str, encoding: str) -> bool:
    if (
        not isinstance(value, str)
        or value != value.strip(" \t")
        or any(char != "\t" and category(char) == "Cc" for char in value)
    ):
        return False
    try:
        value.encode(encoding)
    except UnicodeError:
        return False
    return True


def _request_headers(headers: dict[str, str]) -> dict[str, str]:
    if not isinstance(headers, dict):
        raise APIError("BadRequest", "Invalid download headers.", 400)
    forwarded: dict[str, str] = {}
    for key, value in headers.items():
        if not isinstance(key, str) or not re.fullmatch(
            r"[!#$%&'*+.^_`|~0-9A-Za-z-]+", key
        ):
            raise APIError("BadRequest", "Invalid download headers.", 400)
        name = key.lower()
        if name not in _REQUEST_HEADERS:
            continue
        if not _safe_header_value(value, "ascii") or name in forwarded:
            raise APIError("BadRequest", "Invalid download headers.", 400)
        forwarded[name] = value
    return forwarded


def _validate_download_uri(uri: str) -> None:
    if not isinstance(uri, str) or not uri.strip() or len(uri) > 8192:
        raise APIError("BadRequest", "Invalid artifact URI.", 400)


def _check_artifact_size(size: int) -> None:
    if size > _MAX_ARTIFACT_BYTES:
        raise APIError(
            "BadGateway",
            "This artifact is too large to preview; download it instead.",
            502,
        )


def _invalid_artifact() -> APIError:
    return APIError("BadGateway", "Rollout server returned an invalid artifact.", 502)


async def _read_preview(response: httpx.Response) -> bytes:
    length = response.headers.get("content-length")
    if length is not None:
        if not length.isascii() or not length.isdecimal():
            raise _invalid_artifact()
        try:
            _check_artifact_size(int(length))
        except ValueError:
            raise _invalid_artifact() from None
    encoding = response.headers.get("content-encoding", "identity").strip().lower()
    if encoding not in {"", "identity"}:
        raise _invalid_artifact()
    if response.is_stream_consumed:
        content = response.content
        _check_artifact_size(len(content))
        return content

    content = bytearray()
    async for chunk in response.aiter_raw():
        _check_artifact_size(len(content) + len(chunk))
        content.extend(chunk)
    return bytes(content)


@asynccontextmanager
async def _upstream_errors() -> AsyncIterator[None]:
    """Translate SDK failures into browser-facing gateway errors."""
    try:
        yield
    except APIError as exc:
        if exc.status_code == 500:
            raise APIError(
                "InternalServerError",
                "Rollout server encountered an internal error.",
                500,
            ) from None
        raise APIError(
            exc.code,
            exc.message,
            exc.status_code if 400 <= exc.status_code < 600 else 502,
            **exc.details,
        ) from exc
    except httpx.RequestError as exc:
        raise APIError("BadGateway", "Rollout server is unavailable.", 502) from exc
    except ValidationError as exc:
        raise APIError(
            "BadGateway", "Rollout server returned an invalid response.", 502
        ) from exc


class _DownloadResponse(StreamingResponse):
    def __init__(self, response: httpx.Response, stack: AsyncExitStack):
        self._stack = stack
        super().__init__(
            response.aiter_raw(),
            status_code=response.status_code,
            headers={
                key: value
                for key, value in response.headers.items()
                if key.lower() in _DOWNLOAD_HEADERS
                and _safe_header_value(value, "latin-1")
            },
        )

    @override
    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        try:
            await super().__call__(scope, receive, send)
        finally:
            await self._stack.aclose()


class HarborApiSource:
    def __init__(
        self,
        url: str,
        *,
        api_key: str,
        transport: httpx.AsyncBaseTransport | None = None,
    ):
        _validate_configuration(url, api_key)
        self.client = AsyncHarbor(
            url,
            api_key=api_key,
            client="viewer",
            http_client=httpx.AsyncClient(transport=transport)
            if transport is not None
            else None,
        )

    async def read(self, operation: Operation, parameters: dict[str, Any]) -> Any:
        parameters = _read_parameters(operation, parameters)
        async with _upstream_errors():
            response: BaseModel
            match operation:
                case "jobs":
                    response = await self.client.jobs.list(**parameters)
                case "job":
                    response = JobResponse(
                        job=await self.client.jobs.get(parameters["id"])
                    )
                case "rollouts":
                    response = await self.client.rollouts.list(**parameters)
                case "rollout":
                    response = RolloutResponse(
                        rollout=await self.client.rollouts.get(parameters["id"])
                    )
                case "job_filters":
                    response = await self.client.jobs.filters(**parameters)
                case "rollout_filters":
                    response = await self.client.rollouts.filters(**parameters)
                case "query":
                    response = await self.client.query_sql(parameters["statements"])
                case "schema":
                    response = await self.client.query_schema(**parameters)
                case _:
                    raise APIError("BadRequest", "Unknown viewer operation.", 400)
            return response.model_dump(mode="json")

    async def download(
        self, uri: str, *, method: str, headers: dict[str, str]
    ) -> Response:
        _validate_download_uri(uri)
        if method not in ("GET", "HEAD"):
            raise APIError("BadRequest", "Unsupported download method.", 400)
        request_headers = _request_headers(headers)
        # Keep the SDK context open until the browser finishes or disconnects.
        stack = AsyncExitStack()
        try:
            async with _upstream_errors():
                response = await stack.enter_async_context(
                    self.client.stream_download(
                        uri,
                        method=method,
                        headers=request_headers,
                    )
                )
                return _DownloadResponse(response, stack)
        except BaseException:
            await stack.aclose()
            raise

    async def read_artifact(self, uri: str) -> bytes:
        _validate_download_uri(uri)
        async with _upstream_errors():
            # The SDK buffers unsuccessful downloads before yielding; bound these too.
            async with self.client._client.stream(
                "GET",
                f"{self.client.base_url}/download",
                params={"uri": uri},
                headers=self.client._headers_for(
                    headers={"accept-encoding": "identity"}
                ),
                timeout=self.client.timeout,
                follow_redirects=False,
            ) as response:
                content = await _read_preview(response)
                if response.status_code in {304, 416}:
                    raise APIError(
                        "HTTPError", response.reason_phrase, response.status_code
                    )
                if not response.is_success:
                    _check_response(
                        httpx.Response(
                            response.status_code,
                            content=content,
                            extensions=response.extensions,
                        )
                    )
                return content

    async def submit(
        self, body: dict[str, Any], *, idempotency_key: str | None = None
    ) -> Any:
        # Bind the SDK arguments without parsing or rewriting the job config.
        try:
            submission = self.client.jobs.submit(
                **body, idempotency_key=idempotency_key
            )
        except TypeError as exc:
            raise APIError(
                "BadRequest", "Invalid job submission parameters.", 400
            ) from exc
        async with _upstream_errors():
            return (await submission).model_dump(mode="json")

    async def upload(
        self,
        job_id: str,
        *,
        visibility: PublicJobVisibility | None = None,
        org: str | None = None,
    ) -> UploadJobResponse:
        async with _upstream_errors():
            return await self.client.hub.jobs.upload(
                job_id, visibility=visibility, org=org
            )

    async def control(
        self,
        resource: Literal["jobs", "rollouts"],
        resource_id: str,
        action: str,
        body: dict[str, Any],
        *,
        idempotency_key: str | None = None,
    ) -> Any:
        async with _upstream_errors():
            response: BaseModel
            match resource, action:
                case "jobs", "pause":
                    response = JobResponse(
                        job=await self.client.jobs.pause(resource_id)
                    )
                case "jobs", "resume":
                    response = JobResponse(
                        job=await self.client.jobs.resume(resource_id)
                    )
                case "jobs", "cancel":
                    response = JobResponse(
                        job=await self.client.jobs.cancel(
                            resource_id, force=body.get("force", True)
                        )
                    )
                case "rollouts", "pause":
                    response = RolloutResponse(
                        rollout=await self.client.rollouts.pause(resource_id)
                    )
                case "rollouts", "resume":
                    response = RolloutResponse(
                        rollout=await self.client.rollouts.resume(resource_id)
                    )
                case "rollouts", "cancel":
                    response = RolloutResponse(
                        rollout=await self.client.rollouts.cancel(
                            resource_id, force=body.get("force", True)
                        )
                    )
                case "rollouts", "retry":
                    retried = await self.client.rollouts.retry(
                        resource_id, idempotency_key=idempotency_key
                    )
                    return {"rollout_id": str(retried.rollout_id)}
                case _:
                    raise APIError("BadRequest", "Unknown viewer control.", 400)
            return response.model_dump(mode="json")

    async def close(self) -> None:
        await self.client.close()
