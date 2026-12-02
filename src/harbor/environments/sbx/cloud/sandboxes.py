"""Sandbox lifecycle and sandbox-scoped network policy REST operations.

Management, execution and files use the Sandboxes API. Network policies use the
Cloud policy store; its acknowledged writes do not establish an enforcement barrier.
"""

from __future__ import annotations

import asyncio
import math
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any
from urllib.parse import quote
from uuid import uuid4

import httpx
from pydantic import ValidationError
from tenacity import (
    AsyncRetrying,
    RetryCallState,
    retry_if_exception,
    stop_after_attempt,
    wait_exponential,
)

from ..errors import operation_timeout
from ..options import CloudOptions, validate_url
from .http import (
    ApiError,
    RequestThrottled,
    Sandbox,
    SandboxCore,
    SandboxEndpoint,
    jittered_wait,
    management_retry_stop,
    resource_path,
    retry,
    transient_read,
)

if TYPE_CHECKING:
    from .client import Clients


def _valid_id(value: object, *, allow_slashes: bool = False) -> bool:
    if not isinstance(value, str) or not value:
        return False
    parts = value.split("/") if allow_slashes else [value]
    return all(
        part not in {".", ".."} and re.fullmatch(r"[A-Za-z0-9._~:-]+", part) is not None
        for part in parts
    )


def _valid_identity(name: object, uid: object) -> bool:
    return (
        isinstance(name, str)
        and name.startswith("sandboxes/")
        and _valid_id(name.removeprefix("sandboxes/"))
        and ":" not in name
        and _valid_id(uid, allow_slashes=True)
    )


def _sandbox_path(sandbox: Sandbox) -> str:
    if not _valid_identity(sandbox.name, sandbox.uid):
        raise ValueError("Invalid sandbox resource identity")
    return resource_path(sandbox.name, "sandboxes")


def _positive_timeout(seconds: float) -> float:
    if isinstance(seconds, bool) or not math.isfinite(seconds) or seconds <= 0:
        raise ValueError("Sandbox operation timeout must be positive and finite")
    return seconds


def _poll_interval(seconds: float) -> float:
    if isinstance(seconds, bool) or not math.isfinite(seconds) or seconds < 0:
        raise ValueError("Sandbox poll interval must be finite and nonnegative")
    return seconds


def _valid_image_ref(value: str) -> bool:
    # Docker image names, including registry ports, tags and digest references.
    return (
        isinstance(value, str)
        and re.fullmatch(
            r"(?:[A-Za-z0-9](?:[A-Za-z0-9.-]*[A-Za-z0-9])?(?::[0-9]+)?/"
            r"|\[[0-9A-Fa-f:]+\](?::[0-9]+)?/)?"
            r"[a-z0-9]+(?:(?:[._]|__|-+)[a-z0-9]+)*"
            r"(?:/[a-z0-9]+(?:(?:[._]|__|-+)[a-z0-9]+)*)*"
            r"(?::[A-Za-z0-9_][A-Za-z0-9_.-]{0,127})?"
            r"(?:@[A-Za-z][A-Za-z0-9_+.-]*:[0-9A-Fa-f]{32,})?",
            value,
        )
        is not None
    )


def create_sandbox_request(
    *,
    display_name: str,
    image_ref: str,
    cpus: int,
    memory_mib: int,
    platform: str,
    lifetime_sec: int,
) -> dict[str, Any]:
    """Encode once; persist and replay this same body with its idempotency key."""
    if not isinstance(display_name, str) or not (
        display_name.strip() and display_name.isprintable()
    ):
        raise ValueError("Invalid sandbox display name")
    if not _valid_image_ref(image_ref):
        raise ValueError("Invalid sandbox image reference")
    if type(cpus) is not int or not 1 <= cpus <= 16:
        raise ValueError("Sandbox CPUs must be an integer between 1 and 16")
    if type(memory_mib) is not int or not 1 <= memory_mib <= 32768:
        raise ValueError("Sandbox memory must be an integer between 1 and 32768 MiB")
    if platform not in ("linux/amd64", "linux/arm64"):
        raise ValueError("Unsupported sandbox platform")
    if type(lifetime_sec) is not int or not 1 <= lifetime_sec <= 315_576_000_000:
        raise ValueError("Sandbox lifetime must be a positive duration in seconds")
    os_name, architecture = platform.split("/")
    return {
        "displayName": display_name,
        "imageRef": image_ref,
        "resources": {"cpus": cpus, "memoryMib": memory_mib},
        "platform": {"os": os_name, "architecture": architecture},
        "features": {
            "timeouts": {"timeout": f"{lifetime_sec}s", "onTimeout": "delete"}
        },
    }


@dataclass
class CreationOutcome:
    dispatched: bool = False
    uncertain: bool = False


class CreateOutcomeUnknown(RuntimeError):
    """A later rejection cannot disprove an earlier accepted create."""


def _parse_sandbox(
    data: object, *, recover_create: bool = False, cleanup: bool = False
) -> Sandbox:
    if not isinstance(data, dict) or not _valid_identity(
        data.get("name"), data.get("uid")
    ):
        raise ValueError("Invalid sandbox response identity")
    payload = data
    if cleanup and isinstance(data.get("core"), dict):
        # Endpoint and expiry data are not needed to delete the owned resource.
        payload = {
            "name": data["name"],
            "uid": data["uid"],
            "core": {
                "status": data["core"].get("status"),
                "etag": data["core"].get("etag"),
            },
        }
    try:
        return Sandbox.model_validate(payload)
    except ValidationError:
        if not recover_create:
            raise ValueError("Invalid sandbox response") from None
    # Record the valid identity before ready rejects the malformed create body.
    return Sandbox(
        name=data["name"],
        uid=data["uid"],
        core=SandboxCore(status="invalid", etag=""),
    )


def _status_label(status: str) -> str:
    if status in {
        "creating",
        "starting",
        "running",
        "deleting",
        "failed",
        "stopped",
        "degraded",
        "unspecified",
    }:
        return status
    return "invalid or unknown status"


def _valid_etag(etag: str) -> bool:
    if not etag or etag == "*" or etag.startswith("W/"):
        return False
    if any(not "!" <= char <= "~" for char in etag):
        return False
    if etag.startswith('"'):
        return len(etag) >= 2 and etag.endswith('"') and '"' not in etag[1:-1]
    return "," not in etag and '"' not in etag


def _ambiguous_create(error: BaseException) -> bool:
    return isinstance(error, (httpx.TransportError, TimeoutError)) or (
        isinstance(error, ApiError)
        and (
            error.code in ("unavailable", "deadlineExceeded", "dataLoss")
            or error.status in (502, 503, 504)
        )
    )


def _request_retries(
    clients: Clients, retry: Callable[[BaseException], bool]
) -> AsyncRetrying:
    return AsyncRetrying(
        retry=retry_if_exception(retry),
        wait=jittered_wait(clients.options, floor=0.1),
        stop=management_retry_stop(clients.options.management_rpc_timeout),
        reraise=True,
    )


async def create(
    clients: Clients,
    request: dict[str, object],
    request_id: str,
    outcome: CreationOutcome | None = None,
) -> Sandbox:
    outcome = outcome if outcome is not None else CreationOutcome()
    if not isinstance(request_id, str) or not re.fullmatch(r"[!-~]+", request_id):
        raise ValueError("Invalid sandbox create idempotency key")
    timeout = _positive_timeout(clients.options.management_rpc_timeout)
    retries = _request_retries(
        clients,
        lambda error: isinstance(error, RequestThrottled) or _ambiguous_create(error),
    )
    may_have_created = False
    in_flight = False
    last_error: BaseException | None = None

    def dispatched() -> None:
        nonlocal in_flight
        in_flight = True
        outcome.dispatched = True

    try:
        try:
            async with asyncio.timeout(timeout):
                async for attempt in retries:
                    with attempt:
                        try:
                            in_flight = False
                            response = await clients.management.request(
                                "POST",
                                "/v1/sandboxes",
                                json=request,
                                headers={"Idempotency-Key": request_id},
                                timeout=timeout,
                                on_dispatch=dispatched,
                            )
                            in_flight = False
                            outcome.dispatched = True
                            return _parse_sandbox(response, recover_create=True)
                        except (ApiError, httpx.TransportError, TimeoutError) as error:
                            in_flight = False
                            last_error = error
                            may_have_created |= (
                                outcome.dispatched and _ambiguous_create(error)
                            )
                            outcome.uncertain = may_have_created
                            outcome.dispatched = may_have_created
                            raise
                        except ValueError:
                            if outcome.dispatched:
                                outcome.uncertain = True
                                raise CreateOutcomeUnknown(
                                    "Sandbox create outcome is unknown: invalid response; retain the idempotency key"
                                ) from None
                            raise ValueError(
                                "Sandbox creation failed before dispatch"
                            ) from None
        except TimeoutError:
            if in_flight:
                may_have_created = True
                outcome.uncertain = True
            elif last_error is not None:
                # Expiry while backing off a rejected request did not create a VM.
                raise last_error
            raise
    except (ApiError, httpx.TransportError, TimeoutError) as error:
        if may_have_created:
            raise CreateOutcomeUnknown(
                "Sandbox create outcome is unknown; retain the idempotency key"
            ) from error
        raise
    raise RuntimeError("Sandbox creation attempts exhausted")


def check_identity(owned: Sandbox, observed: Sandbox | None) -> Sandbox:
    if (
        observed is None
        or not _valid_identity(owned.name, owned.uid)
        or (observed.name, observed.uid) != (owned.name, owned.uid)
    ):
        raise RuntimeError("Sandbox response changed the owned resource identity")
    return observed


async def _read(clients: Clients, path: str, **kwargs: Any) -> dict[str, Any]:
    timeout = _positive_timeout(clients.options.management_rpc_timeout)
    rpc_timeout = _positive_timeout(clients.options.rpc_timeout)
    try:
        async with operation_timeout(timeout, "management operation"):
            return await retry(
                clients.options,
                lambda: clients.management.request(
                    "GET", path, timeout=rpc_timeout, **kwargs
                ),
                transient_read,
            )
    except ValueError:
        raise ValueError("Invalid sandbox management response") from None


async def ready(clients: Clients, sandbox: Sandbox) -> Sandbox:
    owned = sandbox
    path = _sandbox_path(owned)
    interval = _poll_interval(clients.options.poll_interval)
    while sandbox.core.status != "running":
        if sandbox.core.status not in ("creating", "starting"):
            raise RuntimeError(
                f"Sandbox failed to reach running state: {_status_label(sandbox.core.status)}"
            )
        await asyncio.sleep(interval)
        sandbox = check_identity(owned, _parse_sandbox(await _read(clients, path)))
    if (
        not isinstance(sandbox.core.endpoint, SandboxEndpoint)
        or not sandbox.core.endpoint.uri
    ):
        raise RuntimeError("Running sandbox has no endpoint")
    try:
        validate_url(sandbox.core.endpoint.uri)
    except ValueError:
        raise ValueError("Invalid sandbox endpoint URL") from None
    try:
        _ = sandbox.expires_at
    except (AttributeError, TypeError, ValueError, OverflowError):
        raise ValueError("Invalid sandbox expiry metadata") from None
    return sandbox


async def _absent(clients: Clients, sandbox: Sandbox, error: ApiError) -> bool:
    if error.status != 404 or error.code != "notFound":
        return False
    # A route-level 404 is also notFound. Confirm through the collection before
    # recording cleanup success, including when the sandbox has already expired.
    token = ""
    seen = set()
    while True:
        result = await _read(
            clients, "/v1/sandboxes", params={"pageToken": token} if token else None
        )
        resources = result.get("sandboxes", [])
        if not isinstance(resources, list):
            raise RuntimeError("Invalid sandbox listing during cleanup")
        for resource in resources:
            observed = _parse_sandbox(resource, cleanup=True)
            if observed.name == sandbox.name or observed.uid == sandbox.uid:
                return False
        token = result.get("nextPageToken", "")
        if not isinstance(token, str) or token in seen:
            raise RuntimeError("Invalid sandbox listing during cleanup")
        if not token:
            return True
        seen.add(token)


async def delete(clients: Clients, sandbox: Sandbox) -> None:
    path = _sandbox_path(sandbox)
    interval = _poll_interval(clients.options.poll_interval)
    timeout = _positive_timeout(clients.options.cleanup_timeout)
    rpc_timeout = _positive_timeout(clients.options.rpc_timeout)
    async with operation_timeout(timeout, "sandbox deletion"):
        try:
            fresh = check_identity(
                sandbox,
                _parse_sandbox(await _read(clients, path), cleanup=True),
            )
        except ApiError as error:
            if await _absent(clients, sandbox, error):
                return
            raise
        if fresh.core.status != "deleting":
            if not _valid_etag(fresh.core.etag):
                raise RuntimeError("Sandbox deletion requires its exact ETag")
            request_id = str(uuid4())
            retries = _request_retries(
                clients,
                lambda error: (
                    isinstance(error, RequestThrottled) or _ambiguous_create(error)
                ),
            )
            try:
                async with operation_timeout(
                    _positive_timeout(clients.options.management_rpc_timeout),
                    "management operation",
                ):
                    response = await retries(
                        clients.management.request,
                        "DELETE",
                        path,
                        headers={
                            "If-Match": fresh.core.etag,
                            "Idempotency-Key": request_id,
                        },
                        timeout=rpc_timeout,
                    )
                if not response:
                    return
                check_identity(sandbox, _parse_sandbox(response, cleanup=True))
            except ApiError as error:
                if await _absent(clients, sandbox, error):
                    return
                if error.status not in (409, 412) and error.status < 500:
                    raise
                observed = check_identity(
                    sandbox, _parse_sandbox(await _read(clients, path), cleanup=True)
                )
                if observed.core.status != "deleting":
                    raise
            except ValueError:
                raise ValueError("Invalid sandbox deletion response") from None
        while True:
            await asyncio.sleep(interval)
            try:
                observed = check_identity(
                    sandbox,
                    _parse_sandbox(await _read(clients, path), cleanup=True),
                )
            except ApiError as error:
                if await _absent(clients, sandbox, error):
                    return
                raise
            if observed.core.status != "deleting":
                raise RuntimeError(
                    f"Sandbox failed to delete: {_status_label(observed.core.status)}"
                )


def policy_base_url(options: CloudOptions) -> str:
    """Resolve the Cloud policy store independently of the management gateway."""
    if options.policy_endpoint:
        return validate_url(options.policy_endpoint)
    base = validate_url(options.endpoint)
    if base == "https://connect.docker.com/sandboxes":
        return "https://api.sandboxes-cloud.docker.com/v1"
    if not base.endswith("/sandboxes"):
        raise ValueError("Set policy_endpoint for a custom Sandboxes API base")
    return f"{base.removesuffix('/sandboxes')}/v1"


class NetworkPolicyClient:
    """Replace only the document belonging to Harbor's sandbox."""

    def __init__(
        self,
        options: CloudOptions,
        client: httpx.AsyncClient,
        *,
        headers: Callable[[], Awaitable[dict[str, str]]],
    ) -> None:
        self.options = options
        self.client = client
        self.retry_attempts = 3
        self.headers = headers

    def _url(self, sandbox_id: str) -> str:
        if not _valid_id(sandbox_id, allow_slashes=True):
            raise ValueError("Invalid sandbox ID for network policy")
        return (
            f"{policy_base_url(self.options)}/sandboxes/"
            f"{quote(sandbox_id, safe='')}/network-policy"
        )

    async def put(self, sandbox_id: str, document: dict[str, object]) -> None:
        await self._request(
            "PUT",
            self._url(sandbox_id),
            json=document,
        )

    async def delete(self, sandbox_id: str) -> None:
        await self._request(
            "DELETE",
            self._url(sandbox_id),
        )

    async def _request(
        self, method: str, url: str, json: dict[str, object] | None = None
    ) -> None:
        async with operation_timeout(
            _positive_timeout(self.options.management_rpc_timeout), "network policy"
        ):
            await self._request_with_retries(method, url, json)

    async def _request_with_retries(
        self, method: str, url: str, json: dict[str, object] | None
    ) -> None:
        async for attempt in AsyncRetrying(
            retry=retry_if_exception(_retryable_policy_error),
            stop=stop_after_attempt(self.retry_attempts + 1),
            wait=_retry_delay,
            reraise=True,
        ):
            with attempt:
                response = await self.client.request(
                    method,
                    url,
                    headers=await self.headers(),
                    follow_redirects=False,
                    json=json,
                )
                if not response.is_success:
                    raise httpx.HTTPStatusError(
                        f"Network policy request failed (HTTP {response.status_code})",
                        request=response.request,
                        response=response,
                    )


def _retryable_policy_error(error: BaseException) -> bool:
    return isinstance(error, httpx.TransportError) or (
        isinstance(error, httpx.HTTPStatusError)
        and (error.response.status_code == 429 or error.response.status_code >= 500)
    )


def _retry_delay(state: RetryCallState) -> float:
    error = state.outcome.exception() if state.outcome is not None else None
    if isinstance(error, httpx.HTTPStatusError):
        retry_after = error.response.headers.get("Retry-After")
        try:
            if retry_after is not None:
                delay = float(retry_after)
                if math.isfinite(delay):
                    return min(max(delay, 0.0), 30.0)
        except ValueError:
            pass
    return wait_exponential(max=8)(state)
