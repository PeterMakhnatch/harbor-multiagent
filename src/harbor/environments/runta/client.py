"""Process-wide Runta client ownership, independent of runtime ownership."""

from __future__ import annotations

import asyncio
import atexit
import ipaddress
import os
import re
import sys
from dataclasses import dataclass, field, replace
from typing import ClassVar
from urllib.parse import urlsplit

from runta import AsyncRunta, ConfigError

from harbor.utils.async_cleanup import register_async_cleanup
from harbor.utils.logger import logger


@dataclass(frozen=True)
class RuntaClientConfig:
    endpoint: str | None = field(repr=False)
    token: str | None = field(repr=False)
    timeout: float
    connection_pool_maxsize: int | None = 250

    def validated(self) -> RuntaClientConfig:
        endpoint = self.endpoint
        token = self.token
        if endpoint is None:
            endpoint = os.getenv("RUNTA_ENDPOINT", "").strip() or None
        if token is None:
            token = os.getenv("RUNTA_TOKEN", "").strip() or None
        _validate_credentials(endpoint, token)
        if (
            isinstance(self.timeout, bool)
            or not isinstance(self.timeout, (int, float))
            or not 0 < self.timeout <= sys.float_info.max
        ):
            raise ValueError("Runta request timeout must be finite and positive")
        if endpoint != self.endpoint or token != self.token:
            return replace(self, endpoint=endpoint, token=token)
        return self


def _is_loopback(host: str) -> bool:
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def _validate_credentials(endpoint: str | None, token: str | None) -> None:
    if endpoint is not None:
        if not isinstance(endpoint, str) or any(
            char.isspace() or ord(char) < 32 or ord(char) == 127 for char in endpoint
        ):
            raise ValueError("Invalid Runta endpoint")
        try:
            url = urlsplit(endpoint)
            valid = (
                bool(url.hostname)
                and (
                    url.scheme == "https"
                    or (url.scheme == "http" and _is_loopback(url.hostname or ""))
                )
                and "@" not in url.netloc
                and re.fullmatch(r"(?:\[[^]]+\]|[^:\[\]]+)(?::[0-9]+)?", url.netloc)
                and (url.port is None or url.port > 0)
                and not any(char in endpoint for char in "?#\\")
            )
        except ValueError:
            valid = False
        if not valid:
            raise ValueError(
                "Runta endpoint must be HTTPS (or loopback HTTP) without credentials, query or fragment"
            )
    if token is not None and (
        not isinstance(token, str) or not re.fullmatch(r"[!-~]+", token)
    ):
        raise ValueError("Runta token must contain only visible ASCII characters")


class RuntaClientLease:
    def __init__(
        self,
        client: AsyncRunta,
        released: asyncio.Future[None],
        manager: RuntaClientManager,
    ) -> None:
        self.client = client
        self._released = released
        self._manager = manager
        self._close_task: asyncio.Task[None] | None = None

    def release(self) -> None:
        if not self._released.done():
            self._released.set_result(None)
            self._close_task = self._manager._release(self._released)

    async def wait_closed(self) -> None:
        """Wait for the idle close initiated by this lease's release, if any."""
        if self._close_task is not None:
            await _wait_for_close(self._close_task, suppress_errors=True)


async def _wait_for_close(
    task: asyncio.Task[None], *, suppress_errors: bool = False
) -> None:
    cancellation: asyncio.CancelledError | None = None
    while not task.done():
        try:
            await asyncio.shield(task)
        except asyncio.CancelledError as exc:
            cancellation = exc
        except Exception:
            if not suppress_errors:
                raise
            break
    try:
        task.result()
    except Exception:
        if not suppress_errors:
            raise
    if cancellation is not None:
        raise cancellation


class RuntaClientManager:
    """Share one client while environments hold leases with compatible settings."""

    _instance: ClassVar[RuntaClientManager | None] = None

    def __init__(self) -> None:
        self._lock = asyncio.Lock()
        self._loop: asyncio.AbstractEventLoop | None = None
        self._client: AsyncRunta | None = None
        self._config: RuntaClientConfig | None = None
        self._leases: set[asyncio.Future[None]] = set()
        self._close_task: asyncio.Task[None] | None = None
        self._automatic_close = False
        self._exit_registered = False
        self._logger = logger.getChild(__name__)

    @classmethod
    def get_instance(cls) -> RuntaClientManager:
        if cls._instance is None:
            cls._instance = cls()
        return cls._instance

    def _check_loop(self) -> None:
        if self._loop is not None and self._loop is not asyncio.get_running_loop():
            raise RuntimeError(
                "Runta shared client cannot be used across event loops; close it on its owning loop first"
            )

    async def acquire(self, config: RuntaClientConfig) -> RuntaClientLease:
        self._check_loop()
        while self._close_task is not None:
            if not self._automatic_close:
                raise RuntimeError("Runta shared client is closing")
            await _wait_for_close(self._close_task, suppress_errors=True)
        async with self._lock:
            if self._close_task is not None:
                raise RuntimeError("Runta shared client is closing")
            config = config.validated()
            if self._client is None:
                try:
                    client = AsyncRunta(
                        endpoint=config.endpoint,
                        token=config.token,
                        timeout=config.timeout,
                        connection_pool_maxsize=config.connection_pool_maxsize,
                    )
                except (ConfigError, OSError, UnicodeError):
                    client = None
                if client is None:
                    raise ConfigError(
                        "Could not initialize Runta client; check endpoint and token settings"
                    )
                self._client = client
                self._config = config
                self._loop = asyncio.get_running_loop()
                register_async_cleanup(self.close)
                if not self._exit_registered:
                    atexit.register(self._cleanup_sync)
                    self._exit_registered = True
            elif self._config != config:
                raise ValueError(
                    "Runta shared client configuration conflicts with the active client; "
                    "concurrent environments must use identical endpoint, token, timeout, "
                    "and connection_pool_maxsize settings"
                )
            released = asyncio.get_running_loop().create_future()
            self._leases.add(released)
            return RuntaClientLease(self._client, released, self)

    def _release(self, released: asyncio.Future[None]) -> asyncio.Task[None] | None:
        self._leases.discard(released)
        if not self._leases and self._client is not None:
            if self._close_task is None:
                self._automatic_close = True
                if self._loop is None:
                    raise RuntimeError("Runta shared client has no owning event loop")
                self._close_task = self._loop.create_task(self._close())
                self._close_task.add_done_callback(self._log_idle_close_error)
            return self._close_task
        return None

    async def close(self) -> None:
        """Wait for runtime cleanup before closing; caller cancellation is shielded."""
        if self._client is None:
            return
        self._check_loop()
        self._automatic_close = False
        if self._close_task is None:
            self._close_task = asyncio.create_task(self._close())
        await _wait_for_close(self._close_task)

    async def _close(self) -> None:
        try:
            # No new leases can be issued once close() creates this task.
            for released in tuple(self._leases):
                await asyncio.shield(released)
            if self._client is not None:
                await self._client.close()
        finally:
            self._client = None
            self._config = None
            self._leases.clear()
            self._loop = None
            self._close_task = None
            self._automatic_close = False
            self._lock = asyncio.Lock()

    def _log_idle_close_error(self, task: asyncio.Task[None]) -> None:
        if not task.cancelled() and (error := task.exception()) is not None:
            sanitized = RuntimeError("Runta client close failed")
            self._logger.debug(
                "Failed to close idle Runta client",
                exc_info=sanitized.with_traceback(error.__traceback__),
            )

    def _cleanup_sync(self) -> None:
        if self._client is None:
            return
        try:
            loop = self._loop
            if loop is not None and not loop.is_closed() and not loop.is_running():
                loop.run_until_complete(self.close())
            elif (
                loop is not None
                and loop.is_closed()
                and all(released.done() for released in self._leases)
            ):
                # Best-effort transport teardown after an unscoped caller has
                # closed its loop. Never dispatch API requests on this new loop.
                asyncio.run(self._close())
            else:
                self._logger.debug("Runta client exit cleanup requires its owning loop")
        except (Exception, asyncio.CancelledError):
            self._logger.debug("Could not close Runta client at process exit")
