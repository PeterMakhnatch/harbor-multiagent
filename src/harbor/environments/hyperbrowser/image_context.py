"""Docker build-context identity helpers for the Hyperbrowser environment."""

from __future__ import annotations

import hashlib
import os
from collections.abc import Callable, Mapping
from pathlib import Path
from stat import S_ISDIR, S_ISLNK, S_ISREG
from typing import Any


_CONTEXT_HASH_VERSION = b"harbor-docker-context-v3"
_MAX_CONTROL_BYTES = 1024 * 1024
_MAX_FILE_BYTES = 64 * 1024**2
_MAX_CONTEXT_BYTES = 4 * 1024**3
_MAX_CONTEXT_ENTRIES = 100_000


def _read_regular(path: Path, limit: int) -> bytes:
    fd = os.open(
        path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    )
    with os.fdopen(fd, "rb") as file:
        stat = os.fstat(fd)
        if not S_ISREG(stat.st_mode) or stat.st_nlink != 1 or stat.st_size > limit:
            raise ValueError(f"Unsafe or oversized build context file: {path}")
        data = file.read(stat.st_size + 1)
    if len(data) != stat.st_size:
        raise ValueError(f"Build context file changed while reading: {path}")
    return data


def _safe_link(context: Path, path: Path) -> None:
    if path.readlink().is_absolute():
        raise ValueError(f"Absolute build context symlink: {path}")
    resolved = path.resolve(strict=True)
    if not resolved.is_relative_to(context) or not resolved.is_file():
        raise ValueError(f"Build context symlink must target an internal file: {path}")


def _selected_dockerignore(
    context: Path,
    dockerfile_path: Path | None,
) -> Path | None:
    if dockerfile_path is not None:
        dockerfile_ignore = Path(f"{dockerfile_path}.dockerignore")
        if dockerfile_ignore.exists() or dockerfile_ignore.is_symlink():
            return dockerfile_ignore
    root_ignore = context / ".dockerignore"
    return root_ignore if root_ignore.exists() or root_ignore.is_symlink() else None


def _dockerignore_matcher(ignore_data: bytes) -> Callable[[str], bool]:
    from hyperbrowser.client.managers.sandboxes.dockerignore import DockerIgnoreMatcher

    text = ignore_data.decode("utf-8-sig")
    lines = text.split("\n")
    if "\x00" in text or len(lines) > 1024 or any(len(line) > 4096 for line in lines):
        raise ValueError("Invalid or oversized .dockerignore")
    return DockerIgnoreMatcher.from_text(text).matches


def _context_entries(
    context: Path,
    ignored: Callable[[str], bool],
    controls: set[Path],
) -> list[Path]:
    entries: set[Path] = set()
    pending = [context]
    count = 0
    while pending:
        root = pending.pop()
        with os.scandir(root) as children:
            for child in children:
                count += 1
                if count > _MAX_CONTEXT_ENTRIES:
                    raise ValueError("Too many build context entries")
                path = Path(child.path)
                relative = path.relative_to(context).as_posix()
                if any(char in relative for char in ("\\", "\r", "\n")):
                    raise ValueError(f"Invalid build context path: {relative!r}")
                relative.encode("utf-8")
                stat = child.stat(follow_symlinks=False)
                if S_ISDIR(stat.st_mode):
                    pending.append(path)
                elif S_ISLNK(stat.st_mode):
                    _safe_link(context, path)
                elif not S_ISREG(stat.st_mode) or stat.st_nlink != 1:
                    raise ValueError(f"Unsafe build context entry: {relative}")
                if path in controls or not ignored(relative):
                    while path != context and path not in entries:
                        entries.add(path)
                        path = path.parent
    return sorted(entries, key=lambda path: path.relative_to(context).as_posix())


def _update_hash_field(hasher: Any, value: bytes) -> None:
    hasher.update(len(value).to_bytes(8, "little"))
    hasher.update(value)


def hyperbrowser_docker_build_context_hash(
    *,
    context: Path,
    dockerfile_path: Path | None = None,
    build_args: Mapping[str, str] | None = None,
    platform: str | None = None,
) -> str:
    """Compute the content-addressed name input for a Hyperbrowser build."""
    hasher = hashlib.blake2b(digest_size=8)
    _update_hash_field(hasher, _CONTEXT_HASH_VERSION)

    if context.is_symlink() or not context.is_dir():
        raise ValueError(f"Invalid build context directory: {context}")
    if dockerfile_path is not None:
        relative = dockerfile_path.absolute().relative_to(context.absolute())
        dockerfile_path = context.resolve() / relative
        if ".." in relative.parts or dockerfile_path.resolve() != dockerfile_path:
            raise ValueError("Dockerfile must be inside the context without symlinks")
    context = context.resolve()
    ignore_path = _selected_dockerignore(context, dockerfile_path)
    if ignore_path and (ignore_path.is_symlink() or not ignore_path.is_file()):
        raise ValueError("Invalid .dockerignore file")
    controls = {path for path in (dockerfile_path, ignore_path) if path is not None}
    ignore_data = _read_regular(ignore_path, _MAX_CONTROL_BYTES) if ignore_path else b""
    entries = _context_entries(context, _dockerignore_matcher(ignore_data), controls)

    if dockerfile_path is not None:
        _update_hash_field(hasher, b"dockerfile")
        _update_hash_field(hasher, dockerfile_path.name.encode())
        _update_hash_field(hasher, _read_regular(dockerfile_path, _MAX_CONTROL_BYTES))

    if ignore_path is not None:
        _update_hash_field(hasher, b"dockerignore")
        _update_hash_field(hasher, ignore_path.name.encode())
        _update_hash_field(hasher, ignore_data)

    total_size = 0
    for path in entries:
        stat = path.lstat()
        if S_ISDIR(stat.st_mode):
            entry_type = b"directory"
        elif S_ISLNK(stat.st_mode):
            entry_type = b"symlink"
        elif S_ISREG(stat.st_mode):
            entry_type = b"file"
        else:
            raise ValueError(f"Unsafe build context entry: {path}")
        _update_hash_field(hasher, entry_type)
        _update_hash_field(hasher, path.relative_to(context).as_posix().encode())
        _update_hash_field(hasher, stat.st_mode.to_bytes(4, "little"))
        if S_ISLNK(stat.st_mode):
            _update_hash_field(hasher, os.readlink(path).encode())
        elif S_ISREG(stat.st_mode):
            total_size += stat.st_size
            if stat.st_size > _MAX_FILE_BYTES or total_size > _MAX_CONTEXT_BYTES:
                raise ValueError(f"Oversized build context: {path}")
            if path not in controls:
                _update_hash_field(hasher, _read_regular(path, stat.st_size))

    if platform is not None:
        _update_hash_field(hasher, b"platform")
        _update_hash_field(hasher, platform.encode())

    if build_args is not None:
        _update_hash_field(hasher, b"build_args")
        for key, value in sorted(build_args.items()):
            _update_hash_field(hasher, key.encode())
            _update_hash_field(hasher, value.encode())

    return hasher.hexdigest()
