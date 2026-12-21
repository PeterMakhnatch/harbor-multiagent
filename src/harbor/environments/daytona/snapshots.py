"""Daytona snapshot lifecycle: resolve, create, wait, and per-name locking."""

from __future__ import annotations

import asyncio
import os
import re
from enum import Enum
from itertools import chain
from logging import Logger
from pathlib import Path
from stat import S_ISDIR, S_ISREG
from typing import TYPE_CHECKING, Any
from weakref import WeakValueDictionary

from tenacity import retry

from harbor.environments.base import SandboxBuildFailedError
from harbor.environments.daytona.utils import (
    SNAPSHOT_CREATE_RETRY,
    SNAPSHOT_CREATE_WAIT,
    SNAPSHOT_GET_RETRY,
    SNAPSHOT_GET_WAIT,
)

if TYPE_CHECKING:
    from daytona import AsyncDaytona, CreateSnapshotParams, Image, Resources

try:
    from daytona import AsyncDaytona, CreateSnapshotParams, Image
    from daytona._async.snapshot import SnapshotState
    from daytona.common.errors import DaytonaError, DaytonaNotFoundError

    _HAS_DAYTONA = True
except ImportError:
    _HAS_DAYTONA = False
    SnapshotState = Any  # ty: ignore[invalid-assignment]


class SnapshotPolicy(Enum):
    """How to handle a snapshot in ERROR state after a successful GET."""

    EXPLICIT = "explicit"  # Fail fast (user-provided template names)
    AUTO = "auto"  # Delete and recreate (content-hash auto snapshots)


class _SnapshotNeedsCreate(Exception):
    """Internal: the locked create path must handle a stale or removing snapshot."""


class _SnapshotLockRegistry:
    """Per-snapshot asyncio locks, lazily created in the running event loop."""

    _locks: WeakValueDictionary[tuple[asyncio.AbstractEventLoop, str], asyncio.Lock] = (
        WeakValueDictionary()
    )

    @classmethod
    async def acquire(cls, snapshot_name: str) -> asyncio.Lock:
        key = (asyncio.get_running_loop(), snapshot_name)
        if (lock := cls._locks.get(key)) is None:
            cls._locks[key] = lock = asyncio.Lock()
        return lock


def _validate_name(name: str) -> str:
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}", name):
        raise ValueError("Invalid Daytona snapshot name")
    return name


def _safe_build_reason(reason: str | None) -> str:
    match = re.search(r"\bexit code: [0-9]{1,10}\b", reason or "")
    return match[0] if match else "provider reported failure"


_BUILDING_STATES = frozenset(("pending", "building", "pulling", "snapshotting"))
_FAILED_STATES = ("error", "build_failed")
_PRIVATE_NAMES = set(
    ".git .ssh .aws .netrc .npmrc .pypirc .docker id_rsa id_ed25519".split()
)


class DaytonaSnapshotService:
    """Resolve, create, and wait for Daytona snapshots."""

    def __init__(
        self,
        *,
        logger: Logger,
        env_hash: str,
        dockerfile_path: Path,
    ) -> None:
        self._logger = logger
        self._env_hash = env_hash
        self._dockerfile_path = dockerfile_path

    def auto_snapshot_name(self) -> str:
        target = os.environ.get("DAYTONA_TARGET")
        if target:
            return _validate_name(f"harbor__{self._env_hash}__{target}__snapshot")
        return _validate_name(f"harbor__{self._env_hash}__snapshot")

    async def resolve_template(
        self,
        daytona: AsyncDaytona,
        snapshot_name: str,
        *,
        assume_global_on_missing: bool,
    ) -> str | None:
        """Return snapshot name to use, or None to fall back to a Dockerfile build.

        A not-found response can be treated as a global snapshot (invisible to GET).
        """
        _validate_name(snapshot_name)
        try:
            return await self._resolve_existing(
                daytona,
                snapshot_name,
                policy=SnapshotPolicy.EXPLICIT,
            )
        except DaytonaNotFoundError:
            if assume_global_on_missing:
                self._logger.debug(
                    "snapshot.get(%s) failed; assuming global snapshot",
                    snapshot_name,
                )
                return snapshot_name
            self._logger.warning(
                "snapshot.get(%s) failed and assume_global_snapshot=False; "
                "falling back to declarative build",
                snapshot_name,
            )
            return None
        except DaytonaError as e:
            raise type(e)("Snapshot lookup failed", status_code=e.status_code) from None

    async def ensure_auto(
        self,
        daytona: AsyncDaytona,
        resources: Resources,
    ) -> str:
        """Ensure an auto-snapshot exists and is active; return its name."""
        snapshot_name = self.auto_snapshot_name()

        name = await self._try_resolve_auto(daytona, snapshot_name)
        if name is not None:
            self._logger.debug("Using existing snapshot: %s", snapshot_name)
            return name

        lock = await _SnapshotLockRegistry.acquire(snapshot_name)
        self._logger.debug("Waiting for snapshot creation lock for %s", snapshot_name)

        async with lock:
            try:
                self._logger.debug(
                    "Acquired snapshot creation lock for %s", snapshot_name
                )
                return await self._ensure_auto_under_lock(
                    daytona, snapshot_name, resources
                )
            except DaytonaError as e:
                raise type(e)("Build failed", status_code=e.status_code) from None

    async def _try_resolve_auto(
        self, daytona: AsyncDaytona, snapshot_name: str
    ) -> str | None:
        """Return snapshot name when ready; None if locked create path is required."""
        try:
            return await self._resolve_existing(
                daytona,
                snapshot_name,
                policy=SnapshotPolicy.AUTO,
            )
        except (_SnapshotNeedsCreate, DaytonaNotFoundError):
            return None
        except DaytonaError as e:
            raise type(e)("Snapshot lookup failed", status_code=e.status_code) from None

    async def _ensure_auto_under_lock(
        self,
        daytona: AsyncDaytona,
        snapshot_name: str,
        resources: Resources,
    ) -> str:
        name = await self._try_resolve_auto(daytona, snapshot_name)
        if name is not None:
            return name
        return await self._create_with_retry(daytona, snapshot_name, resources)

    async def _resolve_existing(
        self,
        daytona: AsyncDaytona,
        snapshot_name: str,
        *,
        policy: SnapshotPolicy,
    ) -> str:
        """Handle a snapshot returned by GET (ACTIVE, PENDING, or ERROR)."""
        snapshot = await self._get_with_retry(daytona, snapshot_name)

        if snapshot.state == SnapshotState.ACTIVE:
            return snapshot_name

        if snapshot.state in _BUILDING_STATES:
            self._logger.debug(
                "Snapshot %s being created by another trial, waiting...",
                snapshot_name,
            )
            return await self._wait_for_active(daytona, snapshot_name)

        if snapshot.state in _FAILED_STATES:
            if policy is SnapshotPolicy.EXPLICIT:
                raise SandboxBuildFailedError(
                    f"Snapshot {snapshot_name} is in {snapshot.state.name} state"
                )
            raise _SnapshotNeedsCreate

        if snapshot.state == SnapshotState.REMOVING and policy is SnapshotPolicy.AUTO:
            raise _SnapshotNeedsCreate

        raise RuntimeError(f"Unexpected snapshot state: {snapshot.state}")

    async def _delete_snapshot(
        self,
        daytona: AsyncDaytona,
        snapshot: Any,
        snapshot_name: str,
    ) -> None:
        try:
            await daytona.snapshot.delete(snapshot)
        except DaytonaNotFoundError:
            return
        else:
            await self._wait_until_deleted(daytona, snapshot_name)

    async def _wait_until_deleted(
        self, daytona: AsyncDaytona, snapshot_name: str, timeout: int = 120
    ) -> None:
        """Daytona deletes asynchronously; creating the name again before the
        delete finishes conflicts, and the conflict path then waits until the
        start timeout for a snapshot that is gone."""
        for _ in range(timeout):
            try:
                await daytona.snapshot.get(snapshot_name)
            except DaytonaNotFoundError:
                return
            except DaytonaError as e:
                if e.status_code in (401, 403):
                    raise
                self._logger.debug("Error checking snapshot deletion")
            await asyncio.sleep(1)
        raise TimeoutError(
            f"Snapshot {snapshot_name} was still being deleted after {timeout}s"
        )

    @retry(retry=SNAPSHOT_GET_RETRY, wait=SNAPSHOT_GET_WAIT, reraise=True)
    async def _get_with_retry(self, daytona: AsyncDaytona, snapshot_name: str) -> Any:
        return await daytona.snapshot.get(snapshot_name)

    async def _get_optional(
        self, daytona: AsyncDaytona, snapshot_name: str
    ) -> Any | None:
        """Best-effort GET without retries (snapshot may not exist)."""
        try:
            return await daytona.snapshot.get(snapshot_name)
        except DaytonaNotFoundError:
            return None

    @retry(
        retry=SNAPSHOT_CREATE_RETRY,
        wait=SNAPSHOT_CREATE_WAIT,
        reraise=True,
    )
    async def _create_with_retry(
        self,
        daytona: AsyncDaytona,
        snapshot_name: str,
        resources: Resources,
    ) -> str:
        existing = await self._get_optional(daytona, snapshot_name)
        if existing is not None:
            if existing.state == SnapshotState.ACTIVE:
                self._logger.debug(
                    "Snapshot %s already active before create", snapshot_name
                )
                return snapshot_name
            if existing.state in _BUILDING_STATES:
                self._logger.debug(
                    "Snapshot %s pending before create, waiting...", snapshot_name
                )
                return await self._wait_for_active(daytona, snapshot_name)
            if existing.state in _FAILED_STATES:
                self._logger.warning(
                    "Removing stale ERROR snapshot %s before retry", snapshot_name
                )
                await self._delete_snapshot(daytona, existing, snapshot_name)
            elif existing.state == SnapshotState.REMOVING:
                await self._wait_until_deleted(daytona, snapshot_name)
            else:
                raise RuntimeError("Snapshot is not in a creatable state")

        self._logger.debug(
            "Creating snapshot: %s (this may take a few minutes)", snapshot_name
        )

        image = self._validated_image()
        build_daytona, should_close = self._build_client_for_snapshot(daytona)
        try:
            await build_daytona.snapshot.create(
                CreateSnapshotParams(
                    name=snapshot_name,
                    image=image,
                    resources=resources,
                )
            )
        except DaytonaError as e:
            if e.status_code == 409:
                self._logger.debug(
                    "Snapshot %s already exists (global), waiting for active",
                    snapshot_name,
                )
                return await self._wait_for_active(daytona, snapshot_name)
            # create() waits for the build itself, so a broken Dockerfile ends
            # here as a plain DaytonaError. Fail it as a build error, with
            # Daytona's reason, instead of deleting the snapshot and retrying.
            failed = await self._get_optional(daytona, snapshot_name)
            if failed is not None and failed.state in _FAILED_STATES:
                raise SandboxBuildFailedError(
                    f"Snapshot {snapshot_name} failed to build: "
                    f"{_safe_build_reason(failed.error_reason or str(e))}"
                ) from None
            raise
        finally:
            if should_close:
                try:
                    await build_daytona.close()
                except Exception:
                    self._logger.warning("Failed to close Daytona build client")

        return await self._wait_for_active(daytona, snapshot_name)

    def _validated_image(self) -> Image:
        try:
            dockerfile = self._dockerfile_path
            root = dockerfile.parent.resolve(strict=True)
            if dockerfile.is_symlink() or not dockerfile.is_file():
                raise ValueError("Dockerfile must be a regular file")
            image = Image.from_dockerfile(root / dockerfile.name)
            text = image.dockerfile()
            secret_arg = r"(?im)^[ \t]*ARG[ \t]+\w*(TOKEN|PASSWORD|SECRET|PRIVATE_KEY|API_KEY)\w*=."
            if not text.strip() or "\x00" in text or re.search(secret_arg, text):
                raise ValueError("Invalid Dockerfile contents")
            ignores = (root / ".dockerignore", Path(f"{dockerfile}.dockerignore"))
            if image._context_list and any(
                p.is_symlink() or p.exists() and p.stat().st_size for p in ignores
            ):
                raise ValueError("Daytona cannot apply .dockerignore to COPY sources")
            for context in image._context_list:
                source = Path(context.source_path)
                archive = Path(context.archive_path or ".")
                if source.resolve(strict=True) != source:
                    raise ValueError("Invalid Daytona COPY source")
                if archive.is_absolute() or ".." in archive.parts:
                    raise ValueError("Invalid Daytona build context path")
                for path in chain((source,), source.rglob("*")):
                    parts = (p.lower() for p in path.relative_to(root).parts)
                    if any(p in _PRIVATE_NAMES or p.startswith(".env") for p in parts):
                        raise ValueError("Sensitive file in Daytona build context")
                    st = path.lstat()
                    regular = S_ISREG(st.st_mode) and st.st_nlink == 1
                    if not (regular or S_ISDIR(st.st_mode)):
                        raise ValueError("Unsafe entry in Daytona build context")
            return image
        except (OSError, DaytonaError, RuntimeError, ValueError):
            raise ValueError("Invalid Daytona Dockerfile or build context") from None

    def _build_client_for_snapshot(
        self, daytona: AsyncDaytona
    ) -> tuple[AsyncDaytona, bool]:
        target = os.environ.get("DAYTONA_TARGET")
        if target and target.upper() == "RL":
            from daytona import DaytonaConfig

            return AsyncDaytona(DaytonaConfig(target="us")), True
        return daytona, False

    async def _wait_for_active(
        self,
        daytona: AsyncDaytona,
        snapshot_name: str,
        timeout: int = 600,
    ) -> str:
        for _ in range(timeout // 5):
            await asyncio.sleep(5)
            try:
                snapshot = await self._get_with_retry(daytona, snapshot_name)
                if snapshot.state == SnapshotState.ACTIVE:
                    self._logger.debug("Snapshot ready: %s", snapshot_name)
                    return snapshot_name
                if snapshot.state in _FAILED_STATES:
                    self._logger.error("Snapshot creation failed: %s", snapshot_name)
                    raise SandboxBuildFailedError(
                        f"Snapshot {snapshot_name} failed to build: "
                        f"{_safe_build_reason(snapshot.error_reason)}"
                    )
            except SandboxBuildFailedError:
                raise
            except DaytonaError as e:
                if e.status_code in (401, 403):
                    raise
                self._logger.warning("Error checking snapshot")

        self._logger.error("Snapshot creation timed out: %s", snapshot_name)
        raise TimeoutError(
            f"Snapshot creation timed out after {timeout}s: {snapshot_name}"
        )
