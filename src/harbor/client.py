"""Typed synchronous and asynchronous clients for a running Harbor API server."""

import os
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager, contextmanager
from pathlib import Path
from tempfile import NamedTemporaryFile
from types import TracebackType
from typing import IO, Any, Literal, Self, overload
from urllib.parse import quote, urlsplit
from uuid import UUID, uuid4

import httpx
from pydantic import BaseModel, RootModel

from harbor.constants import DEFAULT_SERVER_PORT, HARBOR_API_VERSION
from harbor.db.types import PublicJobVisibility
from harbor.models.job.config import JobConfig
from harbor.server.models import (
    APIError,
    AgentsResponse,
    SandboxesResponse,
    DryRunResponse,
    FilterField,
    FilterValuesResponse,
    JobDetail,
    JobFilterValuesRequest,
    JobResponse,
    JobsResponse,
    ListJobsRequest,
    ListRolloutsRequest,
    QueryRequest,
    QueryResponse,
    RetryResponse,
    RolloutDetail,
    RolloutFilterValuesRequest,
    RolloutResponse,
    RolloutsResponse,
    SchemaResponse,
    SqlStatement,
    SubmitResponse,
    UploadJobResponse,
)

__all__ = ["APIError", "AsyncHarbor", "Harbor"]

MAX_ERROR_RESPONSE_BYTES = 1 * 1024 * 1024


def _validate_server_url(url: str) -> None:
    """Require an HTTP(S) server URL without credentials, query, or fragment."""
    error = "Use an HTTP(S) server URL without credentials, query, or fragment."
    if any(ord(c) < 0x20 or ord(c) == 0x7F or c.isspace() for c in url):
        raise ValueError(error)
    try:
        parsed = urlsplit(url)
        _ = parsed.port
    except ValueError:
        raise ValueError(error) from None
    if (
        parsed.scheme not in {"http", "https"}
        or not parsed.hostname
        or parsed.query
        or parsed.fragment
        or parsed.username
        or parsed.password
    ):
        raise ValueError(error)


def _validate_header(value: str, field: str) -> None:
    if any(c in value for c in "\r\n\0"):
        raise ValueError(f"{field} must not contain CR, LF, or NUL.")


def _validate_resource_name(name: str) -> str:
    if (
        not isinstance(name, str)
        or not name
        or name in {".", ".."}
        or any(c in "/\\" or ord(c) < 0x20 or 0x7F <= ord(c) <= 0x9F for c in name)
    ):
        raise ValueError("Invalid discovery resource name.")
    return name


def _validate_max_bytes(max_bytes: int | None) -> None:
    if max_bytes is not None and (
        not isinstance(max_bytes, int) or isinstance(max_bytes, bool) or max_bytes < 0
    ):
        raise ValueError("max_bytes must be a non-negative integer or None.")


@contextmanager
def _download_file(destination: Path) -> Iterator[IO[bytes]]:
    if destination.exists() and not destination.is_symlink() and destination.is_dir():
        raise IsADirectoryError(f"Destination is a directory: {destination}")
    if not destination.parent.is_dir():
        raise FileNotFoundError(
            f"Parent directory does not exist: {destination.parent}"
        )
    temporary = NamedTemporaryFile(dir=destination.parent, delete=False)
    path = Path(temporary.name)
    try:
        with temporary as file:
            yield file
        path.replace(destination)
    finally:
        path.unlink(missing_ok=True)


def _config_json(config: JobConfig | dict[str, Any]) -> dict[str, Any]:
    if isinstance(config, JobConfig):
        # Configs redact credentials on disk, but submission must transmit them.
        return config.model_dump(mode="json", context={"redact_sensitive_env": False})
    return config


def _query_params(model: type[BaseModel], values: dict[str, Any]) -> dict[str, Any]:
    return model.model_validate(values).model_dump(
        mode="json", exclude_none=True, exclude_unset=True
    )


def _idempotency_key(key: str | None) -> str:
    return str(uuid4()) if key is None else key


def _check_response(response: httpx.Response) -> None:
    if response.is_success:
        return
    try:
        payload = response.json()
    except ValueError:
        payload = None
    problem = payload if isinstance(payload, dict) else {}
    code = problem.get("_tag")
    message = problem.get("detail")
    if not isinstance(message, str):
        message = problem.get("title")
    details = {
        key: value
        for key, value in problem.items()
        if key
        not in {
            "type",
            "title",
            "status",
            "detail",
            "instance",
            "_tag",
            "code",
            "message",
            "status_code",
        }
        and (
            isinstance(value, str)
            or isinstance(value, list)
            and all(isinstance(item, str) for item in value)
        )
    }
    raise APIError(
        code if isinstance(code, str) else "HTTPError",
        message if isinstance(message, str) else response.reason_phrase,
        response.status_code,
        **details,
    )


def _check_download_error(response: httpx.Response, body: bytearray) -> None:
    _check_response(
        httpx.Response(
            response.status_code, content=bytes(body), extensions=response.extensions
        )
    )


def _check_stream_error(response: httpx.Response) -> None:
    body = bytearray()
    for chunk in response.iter_bytes():
        body.extend(chunk[: MAX_ERROR_RESPONSE_BYTES - len(body)])
        if len(body) == MAX_ERROR_RESPONSE_BYTES:
            break
    _check_download_error(response, body)


async def _async_check_stream_error(response: httpx.Response) -> None:
    body = bytearray()
    async for chunk in response.aiter_bytes():
        body.extend(chunk[: MAX_ERROR_RESPONSE_BYTES - len(body)])
        if len(body) == MAX_ERROR_RESPONSE_BYTES:
            break
    _check_download_error(response, body)


class _BaseClient:
    def __init__(
        self,
        base_url: str,
        api_key: str | None,
        timeout: float | httpx.Timeout | None,
        client: str,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        key = os.environ.get("HARBOR_API_KEY") if api_key is None else api_key
        _validate_server_url(base_url)
        _validate_header(client, "client")
        if key is not None:
            _validate_header(key, "api_key")
        self._headers = {
            "Harbor-API-Version": HARBOR_API_VERSION,
            "Harbor-Client": client,
        }
        if key:
            self._headers["Authorization"] = f"Bearer {key}"

    def _headers_for(
        self,
        idempotency_key: str | None = None,
        headers: dict[str, str] | None = None,
    ) -> httpx.Headers:
        if idempotency_key is not None:
            _validate_header(idempotency_key, "idempotency_key")
        if headers is not None:
            for name, value in headers.items():
                _validate_header(name, "Header name")
                _validate_header(value, "Header value")
        merged = httpx.Headers(headers)
        merged.update(self._headers)
        if idempotency_key is not None:
            merged["Idempotency-Key"] = idempotency_key
        return merged


class Harbor(_BaseClient):
    """Blocking client. Reuse it across calls and close it at application shutdown.

    An explicitly supplied http_client is also closed by this client.
    """

    def __init__(
        self,
        base_url: str = f"http://127.0.0.1:{DEFAULT_SERVER_PORT}",
        *,
        api_key: str | None = None,
        timeout: float | httpx.Timeout | None = 60,
        client: str = "python_sdk",
        http_client: httpx.Client | None = None,
    ) -> None:
        super().__init__(base_url, api_key, timeout, client)
        self._client = http_client if http_client is not None else httpx.Client()
        self.jobs = Jobs(self)
        self.rollouts = Rollouts(self)
        self.agents = Agents(self)
        self.sandboxes = Sandboxes(self)
        self.hub = Hub(self)

    def close(self) -> None:
        self._client.close()

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self.close()

    def _request[T: BaseModel](
        self,
        method: str,
        path: str,
        response_model: type[T],
        *,
        body: Any = None,
        params: dict[str, Any] | None = None,
        idempotency_key: str | None = None,
        timeout: httpx.Timeout | None = None,
    ) -> T:
        response = self._client.request(
            method,
            f"{self.base_url}/{path}",
            json=body,
            params=params,
            headers=self._headers_for(idempotency_key),
            timeout=timeout if timeout is not None else self.timeout,
            follow_redirects=False,
        )
        _check_response(response)
        return response_model.model_validate_json(response.content)

    def query_sql(self, statements: list[SqlStatement]) -> QueryResponse:
        return self._request(
            "POST",
            "query",
            QueryResponse,
            body=QueryRequest(statements).model_dump(mode="json"),
        )

    def query_schema(self, view: str | None = None) -> SchemaResponse:
        return self._request(
            "GET",
            "query/schema",
            SchemaResponse,
            params={"view": view} if view else None,
        )

    @contextmanager
    def stream_download(
        self,
        uri: str,
        *,
        method: Literal["GET", "HEAD"] = "GET",
        headers: dict[str, str] | None = None,
    ) -> Iterator[httpx.Response]:
        """Open an artifact stream; close it on exit. Preserve 304/416 for callers.

        The response exposes status, headers, and raw or decoded byte iterators.
        """
        with self._client.stream(
            method,
            f"{self.base_url}/download",
            params={"uri": uri},
            headers=self._headers_for(headers=headers),
            timeout=self.timeout,
            follow_redirects=False,
        ) as response:
            if not response.is_success and response.status_code not in {304, 416}:
                _check_stream_error(response)
            yield response

    def download(
        self, uri: str, destination: str | Path, *, max_bytes: int | None = None
    ) -> Path:
        """Replace the destination only on success; max_bytes limits decoded bytes."""
        _validate_max_bytes(max_bytes)
        destination = Path(destination)
        with self.stream_download(uri) as response:
            if not response.is_success:
                _check_stream_error(response)
            with _download_file(destination) as file:
                for chunk in response.iter_bytes():
                    if max_bytes is not None:
                        max_bytes -= len(chunk)
                        if max_bytes < 0:
                            raise ValueError("Download exceeds max_bytes.")
                    file.write(chunk)
        return destination


class AsyncHarbor(_BaseClient):
    """Async counterpart of Harbor, with the same methods and return models.

    Reuse it within one event loop. An explicitly supplied http_client is also
    closed by this client.
    """

    def __init__(
        self,
        base_url: str = f"http://127.0.0.1:{DEFAULT_SERVER_PORT}",
        *,
        api_key: str | None = None,
        timeout: float | httpx.Timeout | None = 60,
        client: str = "python_sdk",
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        super().__init__(base_url, api_key, timeout, client)
        self._client = http_client if http_client is not None else httpx.AsyncClient()
        self.jobs = AsyncJobs(self)
        self.rollouts = AsyncRollouts(self)
        self.agents = AsyncAgents(self)
        self.sandboxes = AsyncSandboxes(self)
        self.hub = AsyncHub(self)

    async def close(self) -> None:
        await self._client.aclose()

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        await self.close()

    async def _request[T: BaseModel](
        self,
        method: str,
        path: str,
        response_model: type[T],
        *,
        body: Any = None,
        params: dict[str, Any] | None = None,
        idempotency_key: str | None = None,
        timeout: httpx.Timeout | None = None,
    ) -> T:
        response = await self._client.request(
            method,
            f"{self.base_url}/{path}",
            json=body,
            params=params,
            headers=self._headers_for(idempotency_key),
            timeout=timeout if timeout is not None else self.timeout,
            follow_redirects=False,
        )
        _check_response(response)
        return response_model.model_validate_json(response.content)

    async def query_sql(self, statements: list[SqlStatement]) -> QueryResponse:
        return await self._request(
            "POST",
            "query",
            QueryResponse,
            body=QueryRequest(statements).model_dump(mode="json"),
        )

    async def query_schema(self, view: str | None = None) -> SchemaResponse:
        return await self._request(
            "GET",
            "query/schema",
            SchemaResponse,
            params={"view": view} if view else None,
        )

    @asynccontextmanager
    async def stream_download(
        self,
        uri: str,
        *,
        method: Literal["GET", "HEAD"] = "GET",
        headers: dict[str, str] | None = None,
    ) -> AsyncIterator[httpx.Response]:
        """Open an artifact stream; close it on exit. Preserve 304/416 for callers.

        The response exposes status, headers, and raw or decoded byte iterators.
        """
        async with self._client.stream(
            method,
            f"{self.base_url}/download",
            params={"uri": uri},
            headers=self._headers_for(headers=headers),
            timeout=self.timeout,
            follow_redirects=False,
        ) as response:
            if not response.is_success and response.status_code not in {304, 416}:
                await _async_check_stream_error(response)
            yield response

    async def download(
        self, uri: str, destination: str | Path, *, max_bytes: int | None = None
    ) -> Path:
        """Replace the destination only on success; max_bytes limits decoded bytes."""
        _validate_max_bytes(max_bytes)
        destination = Path(destination)
        async with self.stream_download(uri) as response:
            if not response.is_success:
                await _async_check_stream_error(response)
            with _download_file(destination) as file:
                async for chunk in response.aiter_bytes():
                    if max_bytes is not None:
                        max_bytes -= len(chunk)
                        if max_bytes < 0:
                            raise ValueError("Download exceeds max_bytes.")
                    file.write(chunk)
        return destination


class Jobs:
    def __init__(self, client: Harbor) -> None:
        self._client = client

    @overload
    def submit(
        self,
        config: JobConfig | dict[str, Any],
        *,
        dry_run: Literal[False] = False,
        relay_inference: bool = False,
        session_id: str | None = None,
        idempotency_key: str | None = None,
    ) -> SubmitResponse: ...

    @overload
    def submit(
        self,
        config: JobConfig | dict[str, Any],
        *,
        dry_run: Literal[True],
        relay_inference: bool = False,
        session_id: str | None = None,
        idempotency_key: str | None = None,
    ) -> DryRunResponse: ...

    @overload
    def submit(
        self,
        config: JobConfig | dict[str, Any],
        *,
        dry_run: bool,
        relay_inference: bool = False,
        session_id: str | None = None,
        idempotency_key: str | None = None,
    ) -> SubmitResponse | DryRunResponse: ...

    def submit(
        self,
        config: JobConfig | dict[str, Any],
        *,
        dry_run: bool = False,
        relay_inference: bool = False,
        session_id: str | None = None,
        idempotency_key: str | None = None,
    ) -> SubmitResponse | DryRunResponse:
        """Submit for background execution, or return the resolved trial count with dry_run=True."""
        return self._client._request(
            "POST",
            "jobs/submit",
            DryRunResponse if dry_run else SubmitResponse,
            body={
                "config": _config_json(config),
                "dry_run": dry_run,
                "relay_inference": relay_inference,
                "session_id": session_id,
            },
            idempotency_key=idempotency_key
            if dry_run
            else _idempotency_key(idempotency_key),
        )

    def get(self, job_id: UUID | str) -> JobDetail:
        return self._client._request(
            "GET", f"jobs/{UUID(str(job_id))}", JobResponse
        ).job

    def list(self, **filters: Any) -> JobsResponse:
        """Accept ListJobsRequest fields; pass next_page_token as page_token."""
        return self._client._request(
            "GET", "jobs", JobsResponse, params=_query_params(ListJobsRequest, filters)
        )

    def pause(self, job_id: UUID | str) -> JobDetail:
        return self._client._request(
            "POST", f"jobs/{UUID(str(job_id))}/pause", JobResponse
        ).job

    def resume(self, job_id: UUID | str) -> JobDetail:
        return self._client._request(
            "POST", f"jobs/{UUID(str(job_id))}/resume", JobResponse
        ).job

    def cancel(self, job_id: UUID | str, *, force: bool = True) -> JobDetail:
        return self._client._request(
            "POST",
            f"jobs/{UUID(str(job_id))}/cancel",
            JobResponse,
            body={"force": force},
        ).job

    def filters(self, field: FilterField, **filters: Any) -> FilterValuesResponse:
        return self._client._request(
            "GET",
            "jobs/filters",
            FilterValuesResponse,
            params=_query_params(JobFilterValuesRequest, {**filters, "field": field}),
        )


class Rollouts:
    def __init__(self, client: Harbor) -> None:
        self._client = client

    def get(self, rollout_id: UUID | str) -> RolloutDetail:
        return self._client._request(
            "GET", f"rollouts/{UUID(str(rollout_id))}", RolloutResponse
        ).rollout

    def list(
        self, *, job_ids: list[UUID | str] | None = None, **filters: Any
    ) -> RolloutsResponse:
        """Accept ListRolloutsRequest fields, including pagination and sorting."""
        return self._client._request(
            "GET",
            "rollouts",
            RolloutsResponse,
            params=_query_params(ListRolloutsRequest, {**filters, "job_ids": job_ids}),
        )

    def pause(self, rollout_id: UUID | str) -> RolloutDetail:
        return self._client._request(
            "POST", f"rollouts/{UUID(str(rollout_id))}/pause", RolloutResponse
        ).rollout

    def resume(self, rollout_id: UUID | str) -> RolloutDetail:
        return self._client._request(
            "POST", f"rollouts/{UUID(str(rollout_id))}/resume", RolloutResponse
        ).rollout

    def cancel(self, rollout_id: UUID | str, *, force: bool = True) -> RolloutDetail:
        return self._client._request(
            "POST",
            f"rollouts/{UUID(str(rollout_id))}/cancel",
            RolloutResponse,
            body={"force": force},
        ).rollout

    def retry(
        self,
        rollout_id: UUID | str,
        *,
        idempotency_key: str | None = None,
    ) -> RetryResponse:
        return self._client._request(
            "POST",
            f"rollouts/{UUID(str(rollout_id))}/retry",
            RetryResponse,
            idempotency_key=_idempotency_key(idempotency_key),
        )

    def filters(self, field: FilterField, **filters: Any) -> FilterValuesResponse:
        return self._client._request(
            "GET",
            "rollouts/filters",
            FilterValuesResponse,
            params=_query_params(
                RolloutFilterValuesRequest, {**filters, "field": field}
            ),
        )


class AsyncJobs:
    def __init__(self, client: AsyncHarbor) -> None:
        self._client = client

    @overload
    async def submit(
        self,
        config: JobConfig | dict[str, Any],
        *,
        dry_run: Literal[False] = False,
        relay_inference: bool = False,
        session_id: str | None = None,
        idempotency_key: str | None = None,
    ) -> SubmitResponse: ...

    @overload
    async def submit(
        self,
        config: JobConfig | dict[str, Any],
        *,
        dry_run: Literal[True],
        relay_inference: bool = False,
        session_id: str | None = None,
        idempotency_key: str | None = None,
    ) -> DryRunResponse: ...

    @overload
    async def submit(
        self,
        config: JobConfig | dict[str, Any],
        *,
        dry_run: bool,
        relay_inference: bool = False,
        session_id: str | None = None,
        idempotency_key: str | None = None,
    ) -> SubmitResponse | DryRunResponse: ...

    async def submit(
        self,
        config: JobConfig | dict[str, Any],
        *,
        dry_run: bool = False,
        relay_inference: bool = False,
        session_id: str | None = None,
        idempotency_key: str | None = None,
    ) -> SubmitResponse | DryRunResponse:
        """Submit for background execution, or return the resolved trial count with dry_run=True."""
        return await self._client._request(
            "POST",
            "jobs/submit",
            DryRunResponse if dry_run else SubmitResponse,
            body={
                "config": _config_json(config),
                "dry_run": dry_run,
                "relay_inference": relay_inference,
                "session_id": session_id,
            },
            idempotency_key=idempotency_key
            if dry_run
            else _idempotency_key(idempotency_key),
        )

    async def get(self, job_id: UUID | str) -> JobDetail:
        return (
            await self._client._request("GET", f"jobs/{UUID(str(job_id))}", JobResponse)
        ).job

    async def list(self, **filters: Any) -> JobsResponse:
        """Accept ListJobsRequest fields; pass next_page_token as page_token."""
        return await self._client._request(
            "GET", "jobs", JobsResponse, params=_query_params(ListJobsRequest, filters)
        )

    async def pause(self, job_id: UUID | str) -> JobDetail:
        return (
            await self._client._request(
                "POST",
                f"jobs/{UUID(str(job_id))}/pause",
                JobResponse,
            )
        ).job

    async def resume(self, job_id: UUID | str) -> JobDetail:
        return (
            await self._client._request(
                "POST",
                f"jobs/{UUID(str(job_id))}/resume",
                JobResponse,
            )
        ).job

    async def cancel(self, job_id: UUID | str, *, force: bool = True) -> JobDetail:
        return (
            await self._client._request(
                "POST",
                f"jobs/{UUID(str(job_id))}/cancel",
                JobResponse,
                body={"force": force},
            )
        ).job

    async def filters(self, field: FilterField, **filters: Any) -> FilterValuesResponse:
        return await self._client._request(
            "GET",
            "jobs/filters",
            FilterValuesResponse,
            params=_query_params(JobFilterValuesRequest, {**filters, "field": field}),
        )


class AsyncRollouts:
    def __init__(self, client: AsyncHarbor) -> None:
        self._client = client

    async def get(self, rollout_id: UUID | str) -> RolloutDetail:
        return (
            await self._client._request(
                "GET", f"rollouts/{UUID(str(rollout_id))}", RolloutResponse
            )
        ).rollout

    async def list(
        self, *, job_ids: list[UUID | str] | None = None, **filters: Any
    ) -> RolloutsResponse:
        """Accept ListRolloutsRequest fields, including pagination and sorting."""
        return await self._client._request(
            "GET",
            "rollouts",
            RolloutsResponse,
            params=_query_params(ListRolloutsRequest, {**filters, "job_ids": job_ids}),
        )

    async def pause(self, rollout_id: UUID | str) -> RolloutDetail:
        return (
            await self._client._request(
                "POST",
                f"rollouts/{UUID(str(rollout_id))}/pause",
                RolloutResponse,
            )
        ).rollout

    async def resume(self, rollout_id: UUID | str) -> RolloutDetail:
        return (
            await self._client._request(
                "POST",
                f"rollouts/{UUID(str(rollout_id))}/resume",
                RolloutResponse,
            )
        ).rollout

    async def cancel(
        self, rollout_id: UUID | str, *, force: bool = True
    ) -> RolloutDetail:
        return (
            await self._client._request(
                "POST",
                f"rollouts/{UUID(str(rollout_id))}/cancel",
                RolloutResponse,
                body={"force": force},
            )
        ).rollout

    async def retry(
        self,
        rollout_id: UUID | str,
        *,
        idempotency_key: str | None = None,
    ) -> RetryResponse:
        return await self._client._request(
            "POST",
            f"rollouts/{UUID(str(rollout_id))}/retry",
            RetryResponse,
            idempotency_key=_idempotency_key(idempotency_key),
        )

    async def filters(self, field: FilterField, **filters: Any) -> FilterValuesResponse:
        return await self._client._request(
            "GET",
            "rollouts/filters",
            FilterValuesResponse,
            params=_query_params(
                RolloutFilterValuesRequest, {**filters, "field": field}
            ),
        )


class Agents:
    """Discover built-in agents and their user-facing kwargs schemas."""

    def __init__(self, client: Harbor) -> None:
        self._client = client

    def list(self) -> AgentsResponse:
        return self._client._request("GET", "agents", AgentsResponse)

    def options(self, name: str) -> dict[str, Any]:
        name = _validate_resource_name(name)
        response = self._client._request(
            "GET", f"agents/{quote(name, safe='')}/options", RootModel[dict[str, Any]]
        )
        return response.root


class Sandboxes:
    """Discover built-in sandboxes and their user-facing kwargs schemas."""

    def __init__(self, client: Harbor) -> None:
        self._client = client

    def list(self) -> SandboxesResponse:
        return self._client._request("GET", "sandboxes", SandboxesResponse)

    def options(self, name: str) -> dict[str, Any]:
        name = _validate_resource_name(name)
        response = self._client._request(
            "GET",
            f"sandboxes/{quote(name, safe='')}/options",
            RootModel[dict[str, Any]],
        )
        return response.root


class AsyncAgents:
    """Discover built-in agents and their user-facing kwargs schemas."""

    def __init__(self, client: AsyncHarbor) -> None:
        self._client = client

    async def list(self) -> AgentsResponse:
        return await self._client._request("GET", "agents", AgentsResponse)

    async def options(self, name: str) -> dict[str, Any]:
        name = _validate_resource_name(name)
        response = await self._client._request(
            "GET", f"agents/{quote(name, safe='')}/options", RootModel[dict[str, Any]]
        )
        return response.root


class AsyncSandboxes:
    """Discover built-in sandboxes and their user-facing kwargs schemas."""

    def __init__(self, client: AsyncHarbor) -> None:
        self._client = client

    async def list(self) -> SandboxesResponse:
        return await self._client._request("GET", "sandboxes", SandboxesResponse)

    async def options(self, name: str) -> dict[str, Any]:
        name = _validate_resource_name(name)
        response = await self._client._request(
            "GET",
            f"sandboxes/{quote(name, safe='')}/options",
            RootModel[dict[str, Any]],
        )
        return response.root


class Hub:
    def __init__(self, client: Harbor) -> None:
        self.jobs = HubJobs(client)


class HubJobs:
    def __init__(self, client: Harbor) -> None:
        self._client = client

    def upload(
        self,
        job_id: UUID | str,
        *,
        visibility: PublicJobVisibility | None = None,
        org: str | None = None,
        timeout: float | None = None,
    ) -> UploadJobResponse:
        """Upload to Hub using server credentials; wait for completion by default."""
        return self._client._request(
            "POST",
            f"hub/jobs/{UUID(str(job_id))}/upload",
            UploadJobResponse,
            body={"visibility": visibility, "org": org},
            timeout=httpx.Timeout(timeout),
        )


class AsyncHub:
    def __init__(self, client: AsyncHarbor) -> None:
        self.jobs = AsyncHubJobs(client)


class AsyncHubJobs:
    def __init__(self, client: AsyncHarbor) -> None:
        self._client = client

    async def upload(
        self,
        job_id: UUID | str,
        *,
        visibility: PublicJobVisibility | None = None,
        org: str | None = None,
        timeout: float | None = None,
    ) -> UploadJobResponse:
        """Upload to Hub using server credentials; wait for completion by default."""
        return await self._client._request(
            "POST",
            f"hub/jobs/{UUID(str(job_id))}/upload",
            UploadJobResponse,
            body={"visibility": visibility, "org": org},
            timeout=httpx.Timeout(timeout),
        )
