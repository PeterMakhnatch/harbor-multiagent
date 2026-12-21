"""Shared per-service compose operations for DinD-based environments.

Modal, Daytona, and GKE all run docker-compose tasks inside a DinD
sandbox/pod and expose the same per-service surface (exec / upload /
download / stop on individual compose services) for sidecar artifact
collection, verifier collect hooks, and agents running in their own
services. The env-level dispatch is identical across
providers: operations targeting the main service delegate to the
environment's regular methods (which apply main-specific defaults such
as workdir, default user, and persistent env), while sidecar-targeted
operations go straight to the provider's DinD compose helper.

Environments mix this in and implement ``_compose_service_transport`` to
return their DinD helper (or raise when not in compose mode).
"""

from __future__ import annotations

import os
import re
from collections.abc import Sequence
from pathlib import Path
from typing import TYPE_CHECKING, override, Protocol

from harbor.environments.base import (
    BaseEnvironment,
    ExecResult,
    ServiceOperationsUnsupportedError,
)

if TYPE_CHECKING:
    _Base = BaseEnvironment
else:
    _Base = object


_SERVICE_NAME = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_.-]*")
_ENV_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_USER = re.compile(r"[\w][\w.-]*(?::[\w][\w.-]*)?", flags=re.ASCII)
_UNSAFE_PATH_CHARS = frozenset(";&|<>$`'\"\\*?[](){}#")
_UNSAFE_HOST_PATH_CHARS = (
    _UNSAFE_PATH_CHARS - {"\\"} if os.name == "nt" else _UNSAFE_PATH_CHARS
)


def _validate_service_name(service: str) -> None:
    if not isinstance(service, str) or not _SERVICE_NAME.fullmatch(service):
        raise ValueError(f"Invalid Docker Compose service name: {service!r}")


def _validate_optional_service(service: str | None) -> None:
    if service is not None:
        _validate_service_name(service)


def _validate_path(path: Path | str, role: str, *, host: bool = False) -> None:
    if not isinstance(path, (str, Path)):
        raise ValueError(f"Invalid {role}: expected a path")
    value = str(path)
    unsafe = _UNSAFE_HOST_PATH_CHARS if host else _UNSAFE_PATH_CHARS
    if (
        not value.strip()
        or not value.isprintable()
        or value.startswith("-")
        or not unsafe.isdisjoint(value)
    ):
        raise ValueError(f"Invalid {role}: {value!r}")


def _validate_transfer(
    service: str | None, source: Path | str, target: Path | str, *, upload: bool
) -> None:
    _validate_optional_service(service)
    _validate_path(source, "transfer source path", host=upload)
    _validate_path(target, "transfer target path", host=not upload)


def _validate_exec_overrides(
    cwd: str | None, env: dict[str, str] | None, user: str | int | None
) -> None:
    if cwd is not None:
        _validate_path(cwd, "exec cwd")
    if user is not None and (
        isinstance(user, bool)
        or not isinstance(user, (str, int))
        or not _USER.fullmatch(str(user))
    ):
        raise ValueError(f"Invalid exec user: {user!r}")
    if env is None:
        return
    for key, value in env.items():
        if not isinstance(key, str) or not _ENV_NAME.fullmatch(key):
            raise ValueError(f"Invalid exec environment variable name: {key!r}")
        if not isinstance(value, str):
            raise ValueError(f"Invalid exec environment variable value for {key!r}")
        if "\0" in value:
            raise ValueError(f"NUL in exec environment variable {key!r}")


class ComposeServiceTransport(Protocol):
    """Per-service operations a DinD compose helper must provide."""

    async def service_exec(
        self,
        command: str,
        *,
        service: str,
        cwd: str | None = None,
        env: dict[str, str] | None = None,
        timeout_sec: int | None = None,
        user: str | int | None = None,
    ) -> ExecResult: ...

    async def service_upload_file(
        self,
        source_path: Path | str,
        target_path: str,
        *,
        service: str,
    ) -> None: ...

    async def service_upload_dir(
        self,
        source_dir: Path | str,
        target_dir: str,
        *,
        service: str,
    ) -> None: ...

    async def service_download_file(
        self,
        source_path: str,
        target_path: Path | str,
        *,
        service: str,
    ) -> None: ...

    async def service_download_dir(
        self,
        source_dir: str,
        target_dir: Path | str,
        *,
        service: str,
    ) -> None: ...

    async def stop_service(self, service: str) -> None: ...

    async def wait_for_services(self, services: list[str]) -> None: ...


class ComposeServiceOpsMixin(_Base):
    """Env-level ``service_*`` dispatch shared by DinD compose providers."""

    @staticmethod
    @override
    def _normalize_extra_docker_compose_paths(
        paths: Sequence[Path | str] | None,
    ) -> list[Path]:
        if isinstance(paths, (str, Path)):
            raise ValueError("Extra Docker Compose paths must be a sequence of paths")
        for path in paths or ():
            _validate_path(path, "extra Docker Compose path", host=True)
        return BaseEnvironment._normalize_extra_docker_compose_paths(paths)

    def _compose_service_transport(
        self, service: str | None
    ) -> ComposeServiceTransport:
        """Return the DinD compose helper, or raise when not in compose mode.

        Implementations should raise ``self._compose_unsupported(service)``
        when the environment is running a single-container (non-compose)
        strategy.
        """
        raise NotImplementedError

    def _compose_unsupported(
        self, service: str | None
    ) -> ServiceOperationsUnsupportedError:
        return ServiceOperationsUnsupportedError(
            f"{self.type()} environment is not running in compose (DinD) "
            f"mode, so it cannot target compose service {service!r}. "
            "Per-service operations require a docker-compose task "
            "environment."
        )

    @override
    async def service_exec(
        self,
        command: str,
        *,
        service: str | None = None,
        cwd: str | None = None,
        env: dict[str, str] | None = None,
        timeout_sec: int | None = None,
        user: str | int | None = None,
    ) -> ExecResult:
        _validate_optional_service(service)
        _validate_exec_overrides(cwd, env, user)
        if "\0" in command:
            raise ValueError("NUL in exec command")
        if service is None or self.is_main_service(service):
            return await self.exec(
                command, cwd=cwd, env=env, timeout_sec=timeout_sec, user=user
            )
        transport = self._compose_service_transport(service)
        # Sidecar execs intentionally do not inherit the main container's
        # workdir, default user, or persistent env -- those are main-specific.
        return await transport.service_exec(
            command,
            service=service,
            cwd=cwd,
            env=env,
            timeout_sec=timeout_sec,
            user=user,
        )

    @override
    async def wait_for_services(self, services: list[str]) -> None:
        if isinstance(services, str) or not services:
            raise ValueError("At least one Docker Compose service name is required")
        for service in services:
            _validate_service_name(service)
        transport = self._compose_service_transport(services[0])
        await transport.wait_for_services(services)

    @override
    async def service_upload_file(
        self,
        source_path: Path | str,
        target_path: str,
        *,
        service: str | None = None,
    ) -> None:
        _validate_transfer(service, source_path, target_path, upload=True)
        if service is None or self.is_main_service(service):
            await self.upload_file(source_path, target_path)
            return
        transport = self._compose_service_transport(service)
        await transport.service_upload_file(source_path, target_path, service=service)

    @override
    async def service_upload_dir(
        self,
        source_dir: Path | str,
        target_dir: str,
        *,
        service: str | None = None,
    ) -> None:
        _validate_transfer(service, source_dir, target_dir, upload=True)
        if service is None or self.is_main_service(service):
            await self.upload_dir(source_dir, target_dir)
            return
        transport = self._compose_service_transport(service)
        await transport.service_upload_dir(source_dir, target_dir, service=service)

    @override
    async def service_download_file(
        self,
        source_path: str,
        target_path: Path | str,
        *,
        service: str | None = None,
    ) -> None:
        _validate_transfer(service, source_path, target_path, upload=False)
        if service is None or self.is_main_service(service):
            await self.download_file(source_path, target_path)
            return
        transport = self._compose_service_transport(service)
        await transport.service_download_file(source_path, target_path, service=service)

    @override
    async def service_download_dir(
        self,
        source_dir: str,
        target_dir: Path | str,
        *,
        service: str | None = None,
    ) -> None:
        _validate_transfer(service, source_dir, target_dir, upload=False)
        if service is None or self.is_main_service(service):
            await self.download_dir(source_dir, target_dir)
            return
        transport = self._compose_service_transport(service)
        await transport.service_download_dir(source_dir, target_dir, service=service)

    @override
    async def service_download_dir_with_exclusions(
        self,
        *,
        source_dir: str,
        target_dir: Path | str,
        exclude: list[str],
        service: str | None = None,
    ) -> None:
        _validate_transfer(service, source_dir, target_dir, upload=False)
        if any("\0" in pattern for pattern in exclude):
            raise ValueError("NUL in directory exclusion pattern")
        await super().service_download_dir_with_exclusions(
            source_dir=source_dir,
            target_dir=target_dir,
            exclude=exclude,
            service=service,
        )

    @override
    async def service_is_dir(
        self,
        path: str,
        *,
        service: str | None = None,
        user: str | int | None = None,
    ) -> bool:
        _validate_optional_service(service)
        _validate_path(path, "directory path")
        _validate_exec_overrides(None, None, user)
        return await super().service_is_dir(path, service=service, user=user)

    @override
    async def stop_service(self, service: str) -> None:
        """Stop one compose service, leaving the rest of the project running."""
        _validate_service_name(service)
        transport = self._compose_service_transport(service)
        await transport.stop_service(service)
