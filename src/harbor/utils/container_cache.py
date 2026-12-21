from __future__ import annotations

import hashlib
import os
from collections.abc import Mapping
from pathlib import Path
from stat import S_IFMT, S_ISDIR, S_ISLNK, S_ISREG


_MAX_CONTEXT_FILES = 50_000
_MAX_CONTEXT_FILE_BYTES = 128 * 1024 * 1024
_MAX_CONTEXT_TOTAL_BYTES = 512 * 1024 * 1024


def _same_file(before: os.stat_result, after: os.stat_result) -> bool:
    return (
        os.path.samestat(before, after)
        and S_IFMT(before.st_mode) == S_IFMT(after.st_mode)
        and before.st_size == after.st_size
        and before.st_mtime_ns == after.st_mtime_ns
        and before.st_ctime_ns == after.st_ctime_ns
    )


def _update_hash_from_regular_file(
    hasher: hashlib.blake2b,
    path: Path,
    max_bytes: int,
    initial: os.stat_result | None = None,
) -> int:
    initial = os.lstat(path) if initial is None else initial
    if not S_ISREG(initial.st_mode):
        raise ValueError(f"Not a regular file: {path}")
    if initial.st_size > max_bytes:
        raise ValueError(f"File exceeds byte limit ({max_bytes}): {path}")

    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    fd = os.open(path, flags)
    try:
        if not _same_file(initial, os.fstat(fd)):
            raise ValueError(f"File changed before reading: {path}")
        total = 0
        while chunk := os.read(fd, min(64 * 1024, initial.st_size - total + 1)):
            total += len(chunk)
            if total > initial.st_size:
                raise ValueError(f"File grew while reading: {path}")
            hasher.update(chunk)
        if (
            total != initial.st_size
            or not _same_file(initial, os.fstat(fd))
            or not _same_file(initial, os.lstat(path))
        ):
            raise ValueError(f"File changed while reading: {path}")
        return total
    finally:
        os.close(fd)


def docker_build_context_hash(
    *,
    context: Path,
    dockerfile_path: Path | None = None,
    build_args: Mapping[str, str] | None = None,
    platform: str | None = None,
) -> str:
    """Compute a stable digest of a container build context.

    Includes filepath (relative), mode, size, content, and optionally the
    Dockerfile, build args, and platform. Symlinks are not followed; their
    target path is hashed instead.
    """
    if not S_ISDIR(os.lstat(context).st_mode):
        raise ValueError(f"Not a context directory: {context}")
    entries: list[Path] = []
    for root, dirs, files in context.walk(top_down=True, follow_symlinks=False):
        if not S_ISDIR(os.lstat(root).st_mode):
            raise ValueError(f"Context directory changed while walking: {root}")
        if len(entries) + len(files) > _MAX_CONTEXT_FILES:
            raise ValueError(f"Context has too many files (limit {_MAX_CONTEXT_FILES})")
        dirs.sort()
        files.sort()
        entries.extend(root / name for name in files)

    hasher = hashlib.blake2b(digest_size=8)
    total_bytes = 0

    # Hash dockerfile separately (it may not be in the context directory)
    if dockerfile_path is not None:
        hasher.update(str(dockerfile_path.name).encode())
        total_bytes += _update_hash_from_regular_file(
            hasher,
            dockerfile_path,
            min(_MAX_CONTEXT_FILE_BYTES, _MAX_CONTEXT_TOTAL_BYTES),
        )

    for path in entries:
        stat = os.lstat(path)
        max_bytes = min(_MAX_CONTEXT_FILE_BYTES, _MAX_CONTEXT_TOTAL_BYTES - total_bytes)
        hasher.update(str(path.relative_to(context)).encode())
        hasher.update(stat.st_mode.to_bytes(4, "little"))
        hasher.update(stat.st_size.to_bytes(8, "little"))
        if S_ISLNK(stat.st_mode):
            payload = os.readlink(path).encode()
            if len(payload) > max_bytes:
                raise ValueError(f"Link exceeds byte limit ({max_bytes}): {path}")
            if not _same_file(stat, os.lstat(path)):
                raise ValueError(f"Link changed while reading: {path}")
            hasher.update(payload)
            total_bytes += len(payload)
        elif S_ISREG(stat.st_mode):
            total_bytes += _update_hash_from_regular_file(hasher, path, max_bytes, stat)
        else:
            raise ValueError(f"Unsupported context file: {path}")

    if platform is not None:
        hasher.update(b"platform\0")
        hasher.update(platform.encode())
        hasher.update(b"\0")

    if build_args is not None:
        hasher.update(b"build_args\0")
        for key, value in sorted(build_args.items()):
            hasher.update(key.encode())
            hasher.update(b"=")
            hasher.update(value.encode())
            hasher.update(b"\0")

    return hasher.hexdigest()
