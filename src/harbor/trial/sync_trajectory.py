"""Sync native session logs over SSH and reuse the agent's ATIF converter."""

import asyncio
import contextlib
import json
import os
import shlex
import stat
import tempfile
from collections.abc import AsyncIterator, Iterator
from io import BytesIO
from itertools import chain
from pathlib import Path, PurePosixPath

from harbor.agents.base import BaseAgent
from harbor.agents.installed.base import BaseInstalledAgent
from harbor.environments.base import BaseEnvironment
from harbor.environments.factory import EnvironmentFactory
from harbor.environments.ssh import SSHAccess, SSHAccessError
from harbor.models.trajectories import Step, Trajectory
from harbor.utils.path_safety import validate_output_path

POLL_INTERVAL_SEC = 2
MAX_SESSION_FILES = 1024
MAX_SESSION_FILE_BYTES = 512 * 1024 * 1024
MAX_SESSION_TOTAL_BYTES = 1024 * 1024 * 1024
MAX_MEDIA_BYTES = 32 * 1024 * 1024
MAX_TRAJECTORY_NODES = 4096


@contextlib.contextmanager
def _atomic_output(target: Path, *, text: bool = False):
    temporary = tempfile.NamedTemporaryFile(
        mode="w" if text else "wb",
        encoding="utf-8" if text else None,
        dir=target.parent,
        prefix=".trajectory-" if text else ".media-",
        suffix=".tmp",
        delete=False,
    )
    try:
        with temporary:
            yield temporary
        os.replace(temporary.name, target)
    finally:
        Path(temporary.name).unlink(missing_ok=True)


def _write_trajectory(
    agent: BaseInstalledAgent, directory: Path, logs_dir: Path
) -> bool:
    """Convert the mirrored session logs and publish the ATIF in ``directory``.

    Returns whether a trajectory was published.
    """
    target = directory / "trajectory.json"
    trajectory = agent.convert_trajectory(logs_dir)
    if trajectory is None:
        return False
    try:
        directory.mkdir(parents=True, exist_ok=True)
        if target.is_symlink():
            return False
        validate_output_path(target, directory)
        _copy_referenced_media(agent.logs_dir, trajectory, directory)
        with _atomic_output(target, text=True) as file:
            json.dump(trajectory.to_json_dict(), file, ensure_ascii=False)
    except (OSError, ValueError):
        agent.logger.debug("Streamed trajectory not ready", exc_info=True)
        return False
    return True


def _trajectory_steps(trajectory: Trajectory) -> Iterator[Step]:
    seen: set[int] = set()
    stack: list[Iterator[Trajectory]] = [iter((trajectory,))]
    while stack:
        node = next(stack[-1], None)
        if node is None:
            stack.pop()
            continue
        if id(node) in seen:
            continue
        if len(seen) >= MAX_TRAJECTORY_NODES:
            raise ValueError("Too many streamed trajectory nodes")
        seen.add(id(node))
        yield from node.steps
        if node.subagent_trajectories:
            if len(node.subagent_trajectories) > MAX_TRAJECTORY_NODES:
                raise ValueError("Too many streamed trajectory children")
            stack.append(iter(node.subagent_trajectories))


def _referenced_media_paths(trajectory: Trajectory) -> set[str]:
    paths: set[str] = set()
    for step in _trajectory_steps(trajectory):
        results = step.observation.results if step.observation is not None else ()
        contents = chain((step.message,), (result.content for result in results))
        for content in contents:
            if not isinstance(content, list):
                continue
            for part in content:
                if part.source is not None:
                    paths.add(part.source.path)
    return paths


def _copy_media_file(source: Path, target: Path) -> None:
    try:
        before = source.lstat()
        if not stat.S_ISREG(before.st_mode) or before.st_size > MAX_MEDIA_BYTES:
            return
        flags = getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
        media = open(source, "rb", opener=lambda p, mode: os.open(p, mode | flags))
    except (FileNotFoundError, NotADirectoryError):
        return
    with media:
        opened = os.fstat(media.fileno())
        if not stat.S_ISREG(opened.st_mode) or not os.path.samestat(before, opened):
            return
        if opened.st_size > MAX_MEDIA_BYTES:
            return
        target.parent.mkdir(parents=True, exist_ok=True)
        with _atomic_output(target) as file:
            remaining = MAX_MEDIA_BYTES
            while chunk := media.read(min(65536, remaining + 1)):
                if len(chunk) > remaining:
                    raise OSError("Media grew beyond the streaming size limit")
                file.write(chunk)
                remaining -= len(chunk)


def _copy_referenced_media(
    source_dir: Path, trajectory: Trajectory, directory: Path
) -> None:
    """Copy the media files a streamed trajectory references beside it.

    A converter saves images and audio next to the agent's own logs dir,
    which is where the streamed ATIF lands too, except in multi-step trials:
    their live trajectory.json goes under the step's agent dir, so relative
    media paths would dangle until the step's logs are archived there.

    A reference that is unsafe to follow is skipped; a copy that fails
    raises ``OSError`` so the caller can hold the trajectory back.
    """
    if source_dir == directory:
        return
    for reference in _referenced_media_paths(trajectory):
        path = Path(reference)
        if "://" in reference or path.anchor or ".." in path.parts or not path.parts:
            continue
        source, target = source_dir / path, directory / path
        try:
            validate_output_path(source, source_dir)
            validate_output_path(target, directory)
        except (ValueError, RuntimeError):
            continue
        if not target.exists():
            _copy_media_file(source, target)


async def _bounded_stdout(
    access: SSHAccess, command: str, limit: int, *, timeout: float | None
) -> bytearray:
    async with access.process(command) as process:
        output = bytearray()
        try:
            if process.stdout is None:
                raise RuntimeError("SSH process has no stdout")
            if process.stdin is not None:
                process.stdin.close()
            async with asyncio.timeout(timeout):
                while chunk := await process.stdout.read(
                    min(65536, limit - len(output) + 1)
                ):
                    if len(output) + len(chunk) > limit:
                        raise ValueError("Streamed SSH output exceeds byte limit")
                    output.extend(chunk)
                if await process.wait() != 0:
                    raise SSHAccessError("SSH command failed")
        finally:
            if process.returncode is None:
                with contextlib.suppress(ProcessLookupError):
                    process.kill()
        return output


async def _mirror_session_logs(
    access: SSHAccess, remote_dir: PurePosixPath, mirror: Path
) -> bool:
    """Extend the local copy of the remote ``*.jsonl`` session logs.

    Native session logs only grow, so each file is read from the end of its
    local copy, and only whole lines are kept: the copy never holds a line the
    agent is still writing. A file that shrank is copied again and a file
    that disappeared is removed. Only transcripts are read, never
    configuration or credentials. Returns whether the copy changed.
    """
    cd = f"cd {shlex.quote(str(remote_dir))} && "
    listing = await _bounded_stdout(
        access,
        cd + "find . -type f -name '*.jsonl' ! -path '*\n*' -exec wc -c {} +",
        MAX_SESSION_FILES * 4096,
        timeout=15,
    )
    remote: dict[str, int] = {}
    total = 0
    if listing and not listing.endswith(b"\n"):
        raise ValueError("Incomplete session listing")
    for line in BytesIO(listing):
        size_text, name_bytes = line[:-1].split(None, 1)
        name = name_bytes.decode()
        if not size_text.isdigit():
            raise ValueError("Invalid session size")
        size = int(size_text)
        if name == "total" and remote:
            continue
        if len(name) > 4096 or name.count("/") > 128:
            raise ValueError("Session path limit exceeded")
        path = PurePosixPath(name)
        if (
            name != "./" + path.as_posix()
            or ".." in path.parts
            or not path.name.endswith(".jsonl")
            or "\x00" in name
            or path.as_posix() in remote
            or len(remote) >= MAX_SESSION_FILES
        ):
            raise ValueError("Invalid session listing")
        total += size
        if size > MAX_SESSION_FILE_BYTES or total > MAX_SESSION_TOTAL_BYTES:
            raise ValueError("Session byte limit exceeded")
        validate_output_path(mirror / path, mirror)
        remote[path.as_posix()] = size
    for name in remote:
        if any(parent.as_posix() in remote for parent in PurePosixPath(name).parents):
            raise ValueError("Conflicting session paths")

    changed = False
    for path in list(mirror.rglob("*.jsonl")):
        if path.relative_to(mirror).as_posix() not in remote:
            path.unlink()
            changed = True
    for name, size in remote.items():
        target = mirror / name
        offset = target.stat().st_size if target.exists() else 0
        if size == offset:
            continue
        if size < offset:
            offset = 0
        complete = await _bounded_stdout(
            access,
            cd + f"tail -c +{offset + 1} -- {shlex.quote(name)}",
            min(MAX_SESSION_FILE_BYTES, MAX_SESSION_TOTAL_BYTES - total + size)
            - offset,
            timeout=None,
        )
        total += max(0, offset + len(complete) - size)
        del complete[complete.rfind(b"\n") + 1 :]
        if offset and not complete:
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open("ab" if offset else "wb") as file:
            file.write(complete)
        changed = True
        del complete
    return changed


@contextlib.asynccontextmanager
async def sync_trajectory(
    environment: BaseEnvironment,
    agent: BaseAgent,
    directory: Path,
    *,
    enabled: bool = True,
) -> AsyncIterator[None]:
    if (
        not enabled
        or not environment.stream_enabled
        or not isinstance(agent, BaseInstalledAgent)
        or agent.remote_session_logs_dir is None
    ):
        yield
        return
    stopping = asyncio.Event()
    remote_dir = agent.remote_session_logs_dir

    async def poll(logs_dir: Path) -> None:
        unpublished = False
        while not stopping.is_set():
            try:
                async with EnvironmentFactory.connect_ssh(
                    environment.stream_handle
                ) as access:
                    while True:
                        try:
                            if await _mirror_session_logs(
                                access, remote_dir, logs_dir / "sessions"
                            ):
                                unpublished = True
                            if unpublished:
                                unpublished = not await asyncio.to_thread(
                                    _write_trajectory, agent, directory, logs_dir
                                )
                        except ValueError:
                            environment.logger.debug(
                                "Trajectory not ready", exc_info=True
                            )
                        if stopping.is_set():
                            return
                        with contextlib.suppress(TimeoutError):
                            await asyncio.wait_for(stopping.wait(), POLL_INTERVAL_SEC)
            except Exception:
                environment.logger.debug("Trajectory download failed", exc_info=True)
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(stopping.wait(), POLL_INTERVAL_SEC)

    # Finish polling before post-run conversion writes the authoritative ATIF.
    # Keeping the agent outside this task preserves its original exception type.
    with tempfile.TemporaryDirectory(prefix="harbor-stream-") as logs_dir:
        worker = asyncio.create_task(poll(Path(logs_dir)))
        try:
            yield
        finally:
            stopping.set()
            with contextlib.suppress(Exception):
                await worker
