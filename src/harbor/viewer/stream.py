"""On-demand browser VS Code over a local SSH forward.

The viewer owns the tunnel and remote editor process. The runner persists only
a sandbox handle and refreshes ATIF separately. The browser must run on the
viewer backend host.
"""

import asyncio
import contextlib
import errno
import ipaddress
import logging
import os
import secrets
import shlex
import socket
import stat
import time
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any
from urllib.parse import urlencode
from uuid import uuid4

import httpx
from fastapi import FastAPI, HTTPException, Request

from harbor.environments.factory import EnvironmentFactory
from harbor.environments.ssh import (
    SSHAccess,
    SSHAccessError,
    StreamHandle,
    STREAM_HANDLE_NAME,
)

logger = logging.getLogger(__name__)
IDLE_TIMEOUT = 300
MAX_EDITORS = 4
MAX_STREAM_HANDLE_BYTES = 64 * 1024


def _has_stream_handle(trial_dir: Path) -> bool:
    try:
        return stat.S_ISREG((trial_dir / STREAM_HANDLE_NAME).lstat().st_mode)
    except OSError:
        return False


def _read_stream_handle_text(trial_dir: Path) -> str:
    path = trial_dir / STREAM_HANDLE_NAME
    before = path.lstat()
    if not stat.S_ISREG(before.st_mode):
        raise ValueError("Stream handle must be a regular file")
    nofollow = getattr(os, "O_NOFOLLOW", 0)
    flags = (
        os.O_RDONLY
        | getattr(os, "O_NONBLOCK", 0)
        | nofollow
        | getattr(os, "O_BINARY", 0)
    )
    try:
        fd = os.open(path, flags)
    except OSError as exc:
        if exc.errno in (errno.ELOOP, errno.ENXIO, errno.ENODEV, errno.EISDIR):
            raise ValueError("Stream handle must be a regular file") from exc
        raise
    try:
        opened = os.fstat(fd)
        if not stat.S_ISREG(opened.st_mode):
            raise ValueError("Stream handle must be a regular file")
        if not nofollow:
            after = path.lstat()
            if (
                not stat.S_ISREG(after.st_mode)
                or not os.path.samestat(before, opened)
                or not os.path.samestat(after, opened)
            ):
                raise ValueError("Stream handle changed while opening")
        limit = MAX_STREAM_HANDLE_BYTES
        if opened.st_size > limit:
            raise ValueError("Stream handle exceeds the size limit")
        chunks: list[bytes] = []
        remaining = limit + 1
        while remaining:
            chunk = os.read(fd, remaining)
            if not chunk:
                break
            chunks.append(chunk)
            remaining -= len(chunk)
        if not remaining:
            raise ValueError("Stream handle exceeds the size limit")
        try:
            return b"".join(chunks).decode("utf-8")
        except UnicodeDecodeError as exc:
            raise ValueError("Stream handle must be valid UTF-8") from exc
    finally:
        os.close(fd)


class StreamError(RuntimeError):
    """A connection failure whose message is safe to show in the viewer."""


class StreamConnection:
    def __init__(self, handle: StreamHandle) -> None:
        self.handle = handle
        self.remote_dir: str | None = None
        self.url: str | None = None
        self.process: asyncio.subprocess.Process | None = None
        self.access: SSHAccess | None = None
        self._resources = contextlib.AsyncExitStack()
        self.last_used = time.monotonic()
        self.task: asyncio.Task[None] | None = None
        self.stage = "initializing the editor"
        self._close_lock = asyncio.Lock()

    @property
    def connected(self) -> bool:
        return (
            self.url is not None
            and self.process is not None
            and self.process.returncode is None
        )

    def status(self) -> dict[str, Any]:
        return {
            "state": "connected" if self.connected else "connecting",
            "url": self.url if self.connected else None,
        }

    async def start(self) -> None:
        try:
            await self._start()
        except StreamError:
            raise
        except SSHAccessError as exc:
            raise StreamError(str(exc)) from exc
        except Exception as exc:
            # SDK exception messages can contain credentials; expose only the
            # operation and exception type, never the raw provider response.
            raise StreamError(
                f"Editor connection failed while {self.stage} ({type(exc).__name__})."
            ) from exc

    async def _start(self) -> None:
        self.stage = "requesting sandbox SSH access"
        self.access = await self._resources.enter_async_context(
            EnvironmentFactory.connect_ssh(self.handle)
        )
        scratch = self.access.scratch_dir
        if (
            not isinstance(scratch, str)
            or not scratch.startswith("/")
            or not scratch.rstrip("/")
            or any(char in scratch for char in "\n\r\0")
        ):
            raise StreamError("Invalid sandbox editor scratch directory.")
        scratch = scratch.rstrip("/")
        remote_dir = self.remote_dir = f"{scratch}/harbor-stream-{uuid4().hex}"
        workspace = self.access.config.workspace
        remote_port = 49152 + secrets.randbelow(16384)
        self.stage = "uploading the editor launcher through SSH"
        root = shlex.quote(remote_dir)
        await self.access.run(
            f"umask 077; mkdir -p -- {root} && cat > {root}/stream.sh",
            input=Path(__file__).with_name("stream.sh").read_bytes(),
        )
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            local_port = listener.getsockname()[1]
        self.stage = "launching code-server and opening the SSH tunnel"
        command = "bash " + " ".join(
            shlex.quote(value)
            for value in (
                remote_dir + "/stream.sh",
                remote_dir,
                str(remote_port),
                workspace,
            )
        )
        self.process = await self._resources.enter_async_context(
            self.access.process(command, forward=(local_port, remote_port))
        )
        self.stage = "waiting for code-server through SSH"
        async with httpx.AsyncClient(
            trust_env=False, timeout=2, follow_redirects=False
        ) as client:
            async with asyncio.timeout(180):
                while True:
                    if self.process.returncode is not None:
                        raise StreamError(
                            "SSH editor session exited. Check SSH forwarding, bash, setsid, code-server prerequisites, and available memory."
                        )
                    try:
                        response = await client.get(
                            f"http://127.0.0.1:{local_port}/healthz"
                        )
                        if response.status_code == 200:
                            self.url = f"http://127.0.0.1:{local_port}/?{urlencode({'folder': workspace})}"
                            return
                    except httpx.HTTPError:
                        pass
                    await asyncio.sleep(1)

    async def close(self) -> None:
        async with self._close_lock:
            self.url = None
            # EOF tells the remote supervisor to terminate only its editor group.
            process, self.process = self.process, None
            access, self.access = self.access, None
            async with self._resources:
                try:
                    if process is not None:
                        if process.stdin is not None:
                            process.stdin.close()
                        if process.returncode is None:
                            with contextlib.suppress(TimeoutError):
                                await asyncio.wait_for(process.wait(), 5)
                        if process.returncode is None:
                            with contextlib.suppress(ProcessLookupError):
                                process.terminate()
                            with contextlib.suppress(TimeoutError):
                                await asyncio.wait_for(process.wait(), 2)
                        if process.returncode is None:
                            with contextlib.suppress(ProcessLookupError):
                                process.kill()
                            await process.wait()
                finally:
                    if access is not None and self.remote_dir is not None:
                        # Also remove partial uploads if startup failed before the supervisor.
                        with contextlib.suppress(Exception):
                            await access.run(
                                f"rm -rf -- {shlex.quote(self.remote_dir)}", timeout=5
                            )


class StreamManager:
    def __init__(self) -> None:
        self.connections: dict[Path, StreamConnection] = {}

    async def connect(self, trial_dir: Path) -> dict[str, Any]:
        handle = StreamHandle.model_validate_json(_read_stream_handle_text(trial_dir))
        connection = self.connections.get(trial_dir)
        if (
            connection is not None
            and connection.task is not None
            and connection.task.done()
            and not connection.connected
        ):
            await self.disconnect(trial_dir, expected=connection)
            connection = self.connections.get(trial_dir)
        if connection is None:
            if len(self.connections) >= MAX_EDITORS:
                raise StreamError(
                    "Disconnect an editor before opening another (limit: 4)"
                )
            connection = StreamConnection(handle)
            self.connections[trial_dir] = connection
            connection.task = asyncio.create_task(
                asyncio.wait_for(connection.start(), timeout=240)
            )
        connection.last_used = time.monotonic()
        try:
            if connection.task is not None:
                await asyncio.shield(connection.task)
        except BaseException:
            await self.disconnect(trial_dir, expected=connection)
            raise
        return connection.status()

    async def disconnect(
        self, trial_dir: Path, *, expected: StreamConnection | None = None
    ) -> None:
        if expected is not None and self.connections.get(trial_dir) is not expected:
            return
        connection = self.connections.pop(trial_dir, None)
        if connection is not None:
            if connection.task is not None and not connection.task.done():
                connection.task.cancel()
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await connection.task
            await connection.close()

    async def reap(self) -> None:
        while True:
            await asyncio.sleep(30)
            for path, connection in list(self.connections.items()):
                if time.monotonic() - connection.last_used > IDLE_TIMEOUT:
                    await self.disconnect(path, expected=connection)

    @contextlib.asynccontextmanager
    async def lifespan(self, app: FastAPI) -> AsyncIterator[None]:
        reaper = asyncio.create_task(self.reap())
        try:
            yield
        finally:
            reaper.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await reaper
            for path in list(self.connections):
                await self.disconnect(path)


def register_stream_endpoints(
    app: FastAPI, jobs_dir: Path, manager: StreamManager
) -> None:
    def directory(job: str, trial: str) -> Path:
        for segment in (job, trial):
            if (
                not isinstance(segment, str)
                or not segment
                or segment in (".", "..")
                or any(char in segment for char in "/\\\0")
                or Path(segment).drive
            ):
                raise HTTPException(404, "Trial not found")
        root = jobs_dir.resolve()
        job_dir = root / job
        path = job_dir / trial
        if job_dir.is_symlink() or path.is_symlink():
            raise HTTPException(404, "Trial not found")
        path = path.resolve()
        if path.parent.parent != root or not path.is_dir():
            raise HTTPException(404, "Trial not found")
        return path

    def require_local(request: Request) -> None:
        # SSH forwards are loopback-only. The browser must run on this host.
        try:
            local = (
                request.client is not None
                and ipaddress.ip_address(request.client.host).is_loopback
            )
        except ValueError:
            local = False
        if not local:
            raise HTTPException(
                403, "Browser VS Code requires a browser on the Harbor viewer host"
            )

    route = "/api/jobs/{job_name}/trials/{trial_name}/stream"

    @app.get(route)
    async def status(
        job_name: str, trial_name: str, request: Request
    ) -> dict[str, Any]:
        require_local(request)
        path = directory(job_name, trial_name)
        connection = manager.connections.get(path)
        if connection is not None:
            connection.last_used = time.monotonic()
            if connection.url is not None and not connection.connected:
                await manager.disconnect(path)
            else:
                return connection.status()
        return {
            "state": "disconnected",
            "available": _has_stream_handle(path),
        }

    @app.post(route)
    async def connect(
        job_name: str, trial_name: str, request: Request
    ) -> dict[str, Any]:
        require_local(request)
        path = directory(job_name, trial_name)
        try:
            return await manager.connect(path)
        except StreamError as exc:
            raise HTTPException(503, str(exc)) from exc
        except (OSError, ValueError):
            raise HTTPException(
                400,
                "No valid stream handle. Run a supported environment with --stream.",
            )
        except Exception:
            # Provider errors may contain authentication URLs or SSH tokens.
            logger.debug("Stream connection failed", exc_info=False)
            raise HTTPException(
                503,
                "Editor connection failed. Check provider credentials, sandbox availability (--no-delete), SSH forwarding, and code-server prerequisites.",
            )

    @app.delete(route)
    async def disconnect(
        job_name: str, trial_name: str, request: Request
    ) -> dict[str, Any]:
        require_local(request)
        path = directory(job_name, trial_name)
        await manager.disconnect(path)
        return {
            "state": "disconnected",
            "available": _has_stream_handle(path),
        }
