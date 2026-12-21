"""Detached REST commands with resumable output and verified cancellation."""

from __future__ import annotations

import asyncio
import base64
import binascii
import codecs
import math
import re
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from time import monotonic
from typing import Any, Literal
from uuid import uuid4

import httpx
from tenacity import AsyncRetrying, retry_if_exception, stop_after_attempt

from harbor.environments.base import ExecResult, OutputCallback

from ..errors import operation_timeout, raise_cleanup_error, settle
from .client import Clients
from .http import (
    ApiError,
    EndpointClient,
    EndpointCredentialExpired,
    resource_path,
    retry_delay,
)
from .http import retry as retry_safe_request


@dataclass(frozen=True, repr=False)
class Command:
    command: str
    cwd: str | None = None
    env: dict[str, str] | None = None
    user: str | int | None = None
    timeout_sec: float | None = None


@dataclass
class CreationOutcome:
    confirmed: bool = False
    uncertain: bool = False


def _validate_text(value: object, field_name: str) -> None:
    if not isinstance(value, str) or re.search(r"[\x00\ud800-\udfff]", value):
        raise ValueError(f"Process {field_name} must be a UTF-8 string without NUL")


def _validate_timeout(timeout: object) -> None:
    if timeout is None:
        return
    if isinstance(timeout, (int, float)) and not isinstance(timeout, bool):
        try:
            if math.isfinite(timeout) and timeout > 0:
                return
        except OverflowError:
            pass
    raise ValueError("Process timeout must be a finite positive number or None")


def _validate_command(command: Command) -> None:
    _validate_text(command.command, "command")
    if command.cwd is not None:
        _validate_text(command.cwd, "cwd")
    if command.env is not None:
        if not isinstance(command.env, Mapping):
            raise ValueError("Process env must be a mapping of strings")
        for key, value in command.env.items():
            _validate_text(key, "env key")
            if not key or "=" in key:
                raise ValueError(
                    "Process env keys must be nonempty and not contain '='"
                )
            _validate_text(value, "env value")
    if command.user is not None:
        if isinstance(command.user, str):
            _validate_text(command.user, "user")
        elif not isinstance(command.user, int) or isinstance(command.user, bool):
            raise ValueError("Process user must be a string or integer")
    _validate_timeout(command.timeout_sec)


def _uint64(value: object, field_name: str) -> int:
    if type(value) is int:
        number = value
    elif isinstance(value, str) and value.isascii() and value.isdigit():
        digits = value.lstrip("0")
        if len(digits) > 20:
            raise ValueError(f"Process output {field_name} is outside uint64 range")
        number = int(digits or "0")
    else:
        raise ValueError(f"Process output {field_name} must be an exact uint64")
    if not 0 <= number <= 2**64 - 1:
        raise ValueError(f"Process output {field_name} is outside uint64 range")
    return number


def _process_path(name: object) -> str:
    if not isinstance(name, str):
        raise ValueError("Process response is missing its resource name")
    _validate_text(name, "resource name")
    return resource_path(name, "processes")


@dataclass
class Capture:
    limit: int
    output_callback: OutputCallback | None = None
    stdout: bytearray = field(default_factory=bytearray)
    stderr: bytearray = field(default_factory=bytearray)
    sequence: int = 0
    cursor: int = 0
    next_poll_at: float = 0
    stdout_decoder: codecs.IncrementalDecoder = field(
        default_factory=lambda: codecs.getincrementaldecoder("utf-8")("replace")
    )
    stderr_decoder: codecs.IncrementalDecoder = field(
        default_factory=lambda: codecs.getincrementaldecoder("utf-8")("replace")
    )

    async def accept(self, chunk: dict[str, Any]) -> None:
        sequence = _uint64(chunk.get("streamSequence"), "streamSequence")
        if sequence == 0:
            raise ValueError("Output chunk streamSequence must be positive")
        stream = chunk.get("stream")
        if stream not in ("stdout", "stderr"):
            raise RuntimeError("Unexpected output stream for a non-PTY command")
        encoded = chunk.get("data", "")
        if not isinstance(encoded, str):
            raise ValueError("Process output data must be a base64 string")
        if sequence <= self.cursor or sequence == self.sequence:
            return
        if sequence < self.sequence:
            raise RuntimeError("Process output streamSequence moved backwards")
        remaining = self.limit - len(self.stdout) - len(self.stderr)
        if len(encoded) > 4 * ((remaining + 2) // 3):
            raise RuntimeError("Command exceeded configured max_output_bytes")
        try:
            # ProtoJSON accepts padded/unpadded standard and URL-safe base64.
            # Normalize explicitly; Python 3.15 deprecates mixed-alphabet decoding.
            if encoded.endswith("=") and (len(encoded) % 4 or encoded.endswith("===")):
                raise ValueError("Invalid base64 padding")
            encoded = encoded.replace("-", "+").replace("_", "/")
            data = base64.b64decode(encoded + "=" * (-len(encoded) % 4), validate=True)
        except (binascii.Error, ValueError):
            raise ValueError("Process output data is not valid base64") from None
        if len(data) > remaining:
            raise RuntimeError("Command exceeded configured max_output_bytes")
        target = self.stdout if stream == "stdout" else self.stderr
        target.extend(data)
        self.sequence = sequence
        if self.output_callback is not None:
            await self.emit(stream, data, final=False)

    async def flush(self) -> None:
        if self.output_callback is None:
            return
        await self.emit("stdout", b"", final=True)
        await self.emit("stderr", b"", final=True)

    async def emit(
        self, output: Literal["stdout", "stderr"], data: bytes, final: bool
    ) -> None:
        callback = self.output_callback
        if callback is None:
            return
        decoder = self.stdout_decoder if output == "stdout" else self.stderr_decoder
        text = decoder.decode(data, final=final)
        if text:
            await callback(text, output)

    def result(self, code: int) -> ExecResult:
        return ExecResult(
            stdout=self.stdout.decode("utf-8", "replace"),
            stderr=self.stderr.decode("utf-8", "replace"),
            return_code=code,
        )


def request(command: Command, session: str) -> dict[str, Any]:
    _validate_command(command)
    return {
        "cmd": [
            "bash",
            "-c",
            'exec bash -c "$1" </dev/null',
            "harbor",
            command.command,
        ],
        "workingDir": command.cwd or "",
        "env": dict(command.env or {}),
        "user": "" if command.user is None else str(command.user),
        "session": session,
    }


def _retryable(error: BaseException, replay_creation: bool) -> bool:
    if isinstance(error, ApiError) and error.code == "dataLoss":
        # Creation can be reconciled with its idempotency key; lost output cannot.
        return replay_creation
    return isinstance(error, (httpx.TransportError, TimeoutError)) or (
        isinstance(error, ApiError)
        and (
            error.code in ("unavailable", "deadlineExceeded")
            or error.status in (429, 502, 503, 504)
        )
    )


async def _retry[T](
    clients: Clients,
    operation: Callable[[], Awaitable[T]],
    *,
    replay_creation: bool = False,
) -> T:
    retries = AsyncRetrying(
        retry=retry_if_exception(lambda error: _retryable(error, replay_creation)),
        stop=stop_after_attempt(clients.options.reconnect_attempts + 1),
        wait=lambda state: retry_delay(state, lambda _: clients.options.poll_interval),
        reraise=True,
    )
    async for attempt in retries:
        with attempt:
            return await operation()
    raise RuntimeError("Process request retry attempts exhausted")


async def consume(clients: Clients, process_id: str, capture: Capture) -> ExecResult:
    path = _process_path(process_id) + "/output"

    async def read_output(runtime: EndpointClient) -> dict[str, Any]:
        # Pace every read, including active output and credential-renewal retries.
        # Keep this state with the cursor so reconnects cannot reset the clock.
        delay = capture.next_poll_at - monotonic()
        if delay > 0:
            await asyncio.sleep(delay)
        capture.next_poll_at = monotonic() + clients.options.poll_interval
        return await runtime.request(
            "GET",
            path,
            params={"resumeFrom": str(capture.cursor)},
            timeout=clients.options.rpc_timeout,
        )

    while True:
        output = await _retry(clients, lambda: clients.call(read_output))
        chunks = output.get("chunks", [])
        if not isinstance(chunks, list) or any(
            not isinstance(chunk, dict) for chunk in chunks
        ):
            raise ValueError("Process output chunks must be an array of objects")
        cursor = _uint64(output.get("nextResumeFrom", 0), "nextResumeFrom")
        code = None
        if "exited" in output:
            exited = output["exited"]
            if not isinstance(exited, dict):
                raise ValueError("Process exited result must be an object")
            # The public ProtoJSON contract omits scalar zero values.
            code = exited.get("exitCode", 0)
            if type(code) is not int or not -(2**31) <= code < 2**31:
                raise ValueError("Process exitCode must be an int32")
        for chunk in chunks:
            await capture.accept(chunk)
        if cursor != capture.sequence or cursor < capture.cursor:
            raise RuntimeError("Output resume cursor does not match received output")
        capture.cursor = cursor
        if code is not None:
            await capture.flush()
            return capture.result(code)


async def running(clients: Clients, session: str) -> list[dict[str, Any]]:
    result: list[dict[str, Any]] = []
    page_token = ""
    seen_tokens: set[str] = set()
    while True:
        page = await _retry(
            clients,
            lambda: clients.call(
                lambda runtime: runtime.request(
                    "GET",
                    "/v1/processes",
                    params={
                        "filter": f"session={session},state=running",
                        "pageToken": page_token,
                    },
                    timeout=clients.options.rpc_timeout,
                ),
            ),
        )
        processes = page.get("processes", [])
        if not isinstance(processes, list) or any(
            not isinstance(process, dict) for process in processes
        ):
            raise ValueError("Process list must be an array of objects")
        for process in processes:
            _process_path(process.get("name"))
        result.extend(processes)
        token = page.get("nextPageToken", "")
        if not isinstance(token, str):
            raise ValueError("Process list nextPageToken must be a string")
        if not token:
            return result
        if token in seen_tokens:
            raise RuntimeError("Process list repeated its pagination token")
        seen_tokens.add(token)
        page_token = token


async def kill(clients: Clients, process_id: str) -> None:
    try:
        # Repeating kill for the same immutable process resource is safe.
        # The caller's cleanup deadline includes requests and retry backoff.
        await retry_safe_request(
            clients.options,
            lambda: clients.call(
                lambda runtime: runtime.request(
                    "POST",
                    _process_path(process_id) + "/signal",
                    json={"signal": "kill"},
                    timeout=clients.options.rpc_timeout,
                ),
            ),
        )
    except ApiError as error:
        if error.code != "notFound":
            raise


async def terminate_session(clients: Clients, session: str) -> None:
    async with asyncio.timeout(clients.options.cleanup_timeout):
        while processes := await running(clients, session):
            for process in processes:
                await kill(clients, process["name"])
            await asyncio.sleep(clients.options.poll_interval)


async def _terminate_after_creation(
    clients: Clients,
    session: str,
    creation: asyncio.Task[dict[str, Any]] | None,
    outcome: CreationOutcome,
) -> None:
    try:
        async with operation_timeout(
            clients.options.cleanup_timeout, "process cleanup"
        ):
            await _settle_and_terminate(clients, session, creation, outcome)
    finally:
        if creation is not None and not creation.done():
            creation.cancel()
            creation.add_done_callback(
                lambda task: None if task.cancelled() else task.exception()
            )


async def _settle_and_terminate(
    clients: Clients,
    session: str,
    creation: asyncio.Task[dict[str, Any]] | None,
    outcome: CreationOutcome,
) -> None:
    unsettled = False
    if creation is not None and not creation.done():
        # An empty session list cannot prove absence while its create is still
        # in flight. Settle that same request/key before inspecting the session.
        done, _ = await asyncio.wait(
            {creation}, timeout=clients.options.cleanup_timeout / 2
        )
        if not done:
            creation.cancel()
            creation.add_done_callback(
                lambda task: None if task.cancelled() else task.exception()
            )
            unsettled = True
        elif not creation.cancelled():
            creation.exception()
    await terminate_session(clients, session)
    if not outcome.confirmed and (unsettled or outcome.uncertain):
        raise RuntimeError(
            "Process create outcome is unknown; "
            "delete the sandbox before running another command"
        )


async def _complete_session_cleanup(
    clients: Clients,
    session: str,
    creation: asyncio.Task[dict[str, Any]] | None,
    outcome: CreationOutcome,
    original: BaseException | None = None,
) -> None:
    """Own creation settlement and termination despite further cancellations."""
    cleanup = asyncio.create_task(
        _terminate_after_creation(clients, session, creation, outcome)
    )
    try:
        await settle(cleanup)
    except BaseException as error:
        if not cleanup.done() or cleanup.cancelled() or cleanup.exception() is not None:
            clients.command_usable = False
        if (
            isinstance(error, asyncio.CancelledError)
            and isinstance(original, asyncio.CancelledError)
            and cleanup.done()
            and not cleanup.cancelled()
        ):
            cleanup.result()
            return
        raise


async def execute(
    clients: Clients,
    command: Command,
    output_callback: OutputCallback | None = None,
) -> ExecResult:
    session = str(uuid4())
    body = request(command, session)
    creation: asyncio.Task[dict[str, Any]] | None = None
    outcome = CreationOutcome()
    timeout = command.timeout_sec
    if timeout is None:
        timeout = clients.options.command_timeout
        _validate_timeout(timeout)
    try:
        async with asyncio.timeout(timeout):
            creation = asyncio.create_task(
                _create_process(clients, body, session, outcome)
            )
            try:
                process = await asyncio.shield(creation)
            except asyncio.CancelledError:
                if creation.cancelled():
                    # shield synthesizes cancellation when the child is cancelled;
                    # retain the child's original exception for cleanup reporting.
                    creation.result()
                raise
            _process_path(process.get("name"))
            return await consume(
                clients,
                process["name"],
                Capture(clients.options.max_output_bytes, output_callback),
            )
    except BaseException as command_error:
        if clients.deleting:
            # The caller is deleting the entire VM. Do not let runtime process
            # cleanup consume the management deletion budget on a dead endpoint.
            if creation is not None and not creation.done():
                creation.cancel()
                creation.add_done_callback(
                    lambda task: None if task.cancelled() else task.exception()
                )
            raise
        try:
            await _complete_session_cleanup(
                clients, session, creation, outcome, command_error
            )
        except BaseException as cleanup_error:
            raise_cleanup_error(
                "Command failed and process cleanup failed",
                command_error,
                cleanup_error,
            )
        raise


async def create_process(
    clients: Clients,
    command: Command,
    session: str,
    outcome: CreationOutcome | None = None,
) -> dict[str, Any]:
    return await _create_process(
        clients,
        request(command, session),
        session,
        outcome if outcome is not None else CreationOutcome(),
    )


async def _create_process(
    clients: Clients,
    body: dict[str, Any],
    session: str,
    outcome: CreationOutcome,
) -> dict[str, Any]:

    async def create(runtime: EndpointClient) -> dict[str, Any]:
        try:
            response = await runtime.request(
                "POST",
                "/v1/processes",
                json=body,
                headers={"Idempotency-Key": session},
                timeout=clients.options.rpc_timeout,
            )
            _process_path(response.get("name"))
        except EndpointCredentialExpired:
            # Raised before dispatch; Clients.call renews without remote effects.
            raise
        except ApiError as error:
            # An earlier ambiguous attempt stays uncertain even if a later
            # attempt is rejected. Only a same-key resource response resolves it.
            outcome.uncertain |= error.code not in {
                "invalidArgument",
                "failedPrecondition",
                "permissionDenied",
                "unauthenticated",
                "unimplemented",
                "resourceExhausted",
                "notFound",
            }
            raise
        except BaseException:
            outcome.uncertain = True
            raise
        outcome.confirmed = True
        return response

    return await _retry(
        clients,
        lambda: clients.call(create),
        replay_creation=True,
    )
