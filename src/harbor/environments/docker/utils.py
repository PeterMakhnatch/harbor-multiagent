import asyncio
import functools
import logging
import math
import os
import re
from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager, suppress
from datetime import datetime, timezone
from pathlib import Path

import filelock
import platformdirs

from harbor.utils.container_cache import docker_build_context_hash
from harbor.utils.env import is_sensitive_env_key

_BUILD_LOCK_FILENAME = ".harbor-docker-build.lock"
_BUILD_LOG_TAIL_BYTES = 64 * 1024
_CONTROL_CHARS = re.compile(r"[\x00-\x1f\x7f-\x9f]")


def _validate_text(value: str, name: str) -> None:
    if _CONTROL_CHARS.search(value):
        raise ValueError(f"{name} must not contain control characters")


def _validate_image_name(value: str, name: str) -> None:
    _validate_text(value, name)
    if (
        not value
        or value.startswith("-")
        or "," in value
        or any(char.isspace() for char in value)
    ):
        raise ValueError(f"{name} must be a valid image name")


def _validate_build_inputs(
    image_name: str,
    build_args: Mapping[str, str],
    platform: str,
    timeout_sec: float | None,
    *,
    name: str,
) -> None:
    _validate_image_name(image_name, name)
    _validate_text(platform, "platform")
    if not platform.strip():
        raise ValueError("platform must not be blank")
    for key, value in build_args.items():
        _validate_text(key, "build argument key")
        if not key or "=" in key or any(char.isspace() for char in key):
            raise ValueError("build argument key must be a nonempty name")
        _validate_text(value, "build argument value")
    if timeout_sec is not None and (not math.isfinite(timeout_sec) or timeout_sec <= 0):
        raise ValueError("timeout_sec must be finite and positive")


@asynccontextmanager
async def _cleanup_on_interrupt(
    process: asyncio.subprocess.Process, *, drain_pipes: bool = False
) -> AsyncIterator[None]:
    try:
        yield
    except (asyncio.CancelledError, TimeoutError):
        with suppress(OSError):
            with suppress(ProcessLookupError):
                process.kill()
            try:
                if drain_pipes:
                    await process.communicate()
            finally:
                await process.wait()
        raise


def _build_log_tail(path: Path) -> str:
    with path.open("rb") as stream:
        size = stream.seek(0, os.SEEK_END)
        stream.seek(max(0, size - _BUILD_LOG_TAIL_BYTES))
        return stream.read(_BUILD_LOG_TAIL_BYTES).decode(errors="replace")


@functools.cache
def _docker_build_cache_dir() -> Path:
    return platformdirs.user_cache_path("harbor") / "docker_build"


def _cache_dir_name(docker_name: str, hash_key: str) -> str:
    sanitized = "".join(
        char if char.isalnum() or char in "._-" else "-" for char in docker_name
    ).strip(".-")
    return f"{sanitized or 'image'}-{hash_key}"


def _compute_image_name(
    docker_name: str,
    hash_key: str,
) -> str:
    return f"{docker_name}--{hash_key}"


async def default_docker_platform() -> str:
    """Return the current Docker daemon platform in buildx form."""
    process = await asyncio.create_subprocess_exec(
        "docker",
        "version",
        "--format",
        "{{.Server.Os}}/{{.Server.Arch}}",
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    async with _cleanup_on_interrupt(process, drain_pipes=True):
        stdout, stderr = await process.communicate()
    if process.returncode != 0:
        raise RuntimeError(
            f"Failed to detect Docker platform: {stderr.decode(errors='replace')}"
        )

    platform = stdout.decode(errors="replace")
    platform = (
        platform.removesuffix("\r\n")
        if platform.endswith("\r\n")
        else platform.removesuffix("\n")
    )
    if _CONTROL_CHARS.search(platform):
        raise RuntimeError("Failed to detect Docker platform: invalid output")
    platform = platform.strip()
    if not platform:
        raise RuntimeError("Failed to detect Docker platform: empty output")
    return platform


async def remote_docker_image_exists(
    image_url: str,
    logger: logging.Logger | None = None,
) -> bool:
    """Check whether a Docker image exists in a remote registry.

    Uses ``docker manifest inspect`` which requires the Docker CLI to be
    authenticated for the target registry.
    """
    _validate_image_name(image_url, "image_url")
    cmd = ["docker", "manifest", "inspect", image_url]
    try:
        process = await asyncio.create_subprocess_exec(
            *cmd,
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL,
        )
        async with _cleanup_on_interrupt(process):
            await process.wait()
        return process.returncode == 0
    except Exception as e:
        if logger is not None:
            logger.warning(
                f"Failed to check for existing image {image_url}, will attempt build. "
                f"Error: {e}"
            )
        return False


async def build_docker_image_with_buildx(
    *,
    docker_image_name: str,
    context: Path,
    dockerfile_path: Path,
    build_log_path: Path,
    build_args: Mapping[str, str],
    platform: str,
    push: bool = False,
    ignore_existing_tag_push_error: bool = False,
    timeout_sec: float | None = None,
) -> None:
    """Build a Docker image with buildx.

    When *push* is ``True``, the image is exported directly to a registry
    without tagging or loading it into the local daemon.  When ``False``, the
    image is loaded into the local Docker daemon.
    """
    _validate_build_inputs(
        docker_image_name, build_args, platform, timeout_sec, name="docker_image_name"
    )
    command = [
        "docker",
        "buildx",
        "build",
        f"--file={dockerfile_path}",
        *[f"--build-arg={key}={value}" for key, value in build_args.items()],
        f"--platform={platform}",
    ]
    if push:
        command.append(f"--output=type=image,name={docker_image_name},push=true")
    else:
        command.append(f"--output=type=docker,name={docker_image_name}")
    command.append(str(context))

    build_log_path.parent.mkdir(parents=True, exist_ok=True)
    with build_log_path.open("w") as logf:
        proc = await asyncio.create_subprocess_exec(
            *command,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=logf,
            stderr=logf,
        )
        try:
            async with _cleanup_on_interrupt(proc):
                await asyncio.wait_for(proc.wait(), timeout=timeout_sec)
        except TimeoutError as exc:
            raise RuntimeError(
                f"Timed out building Docker image {docker_image_name}. "
                f"See {build_log_path} for details."
            ) from exc

    if proc.returncode != 0:
        if (
            push
            and ignore_existing_tag_push_error
            and await remote_docker_image_exists(docker_image_name)
        ):
            return

        if any(is_sensitive_env_key(key) for key in build_args):
            output = "[omitted: sensitive build arguments]"
        else:
            output = _build_log_tail(build_log_path)

        raise RuntimeError(
            f"Failed to build Docker image {docker_image_name}, "
            f"exit code {proc.returncode}, output: {output}"
        )


async def docker_image_exists(docker_image_name: str) -> bool:
    _validate_image_name(docker_image_name, "docker_image_name")
    try:
        process = await asyncio.create_subprocess_exec(
            "docker",
            "image",
            "inspect",
            docker_image_name,
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL,
        )
    except OSError:
        return False

    async with _cleanup_on_interrupt(process):
        await process.wait()
    return process.returncode == 0


async def ensure_docker_image_built(
    *,
    docker_name: str,
    docker_build_context: Path,
    dockerfile_path: Path,
    build_args: Mapping[str, str],
    platform: str,
    push: bool = False,
    ignore_existing_tag_push_error: bool = False,
    timeout_sec: float | None = None,
    logger: logging.Logger | None = None,
) -> str:
    """Ensure a content-addressed Docker image exists.

    The returned image name is content-addressed, where the hash covers the
    Dockerfile, build context contents, build args, and Docker platform.
    Concurrent callers for the same image share a filesystem lock and re-check
    image availability after acquiring it.

    When ``push=True``, the image is checked in and exported to a remote
    registry instead of the local Docker daemon. This is intended for sandbox
    providers that cannot run ``docker build`` locally but can pull a prebuilt
    image from a registry.
    """
    _validate_build_inputs(
        docker_name, build_args, platform, timeout_sec, name="docker_name"
    )
    hash_key = docker_build_context_hash(
        context=docker_build_context,
        dockerfile_path=dockerfile_path,
        build_args=build_args,
        platform=platform,
    )
    docker_image_name = _compute_image_name(
        docker_name,
        hash_key,
    )

    cache_dir = _docker_build_cache_dir() / _cache_dir_name(docker_name, hash_key)
    lockfile = cache_dir / _BUILD_LOCK_FILENAME
    build_log_path = cache_dir / "build.log"

    async def _check_image_exists() -> bool:
        if push:
            return await remote_docker_image_exists(docker_image_name, logger=logger)
        return await docker_image_exists(docker_image_name)

    if await _check_image_exists():
        return docker_image_name

    lockfile.parent.mkdir(parents=True, exist_ok=True)
    async with filelock.AsyncFileLock(lockfile):
        if await _check_image_exists():
            return docker_image_name

        if logger is not None:
            logger.debug(
                "Building Docker image %s from %s using %s at %s",
                docker_image_name,
                docker_build_context,
                dockerfile_path,
                datetime.now(timezone.utc),
            )
        await build_docker_image_with_buildx(
            docker_image_name=docker_image_name,
            context=docker_build_context,
            dockerfile_path=dockerfile_path,
            build_log_path=build_log_path,
            build_args=build_args,
            timeout_sec=timeout_sec,
            platform=platform,
            push=push,
            ignore_existing_tag_push_error=ignore_existing_tag_push_error,
        )

    if not await _check_image_exists():
        location = "remote registry" if push else "local Docker daemon"
        raise RuntimeError(
            f"Image {docker_image_name} was built but is not available in {location}"
        )
    return docker_image_name
