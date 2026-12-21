"""Artifact transfers, independent of execution records and artifact maps."""

import asyncio
import shutil
import stat
import tempfile
from collections.abc import Iterator
from pathlib import Path
from typing import Protocol, override
from urllib.parse import urlsplit
from urllib.request import url2pathname

from harbor.server.models import DownloadMetadata


class Storage(Protocol):
    """Uploads return durable URIs. Directory URIs end in / and preserve child paths.

    Backends subclass Storage to inherit the optional capabilities below, which
    return None when a backend does not support them.
    """

    async def upload(self, source: Path, key: str) -> str: ...
    async def download(self, uri: str, destination: Path) -> None: ...

    def local_path(self, uri: str) -> Path | None:
        """Return a local file to serve directly; the backend enforces its root."""
        return None

    async def stat(self, uri: str) -> DownloadMetadata | None:
        """Return size and optional name/type for HEAD without transferring."""
        return None


def artifact_paths(directory: Path) -> Iterator[Path]:
    """Include files and empty directories; exclude temporary and external paths."""
    if directory.is_symlink():
        return
    directory = directory.resolve()
    for path in sorted(directory.rglob("*")):
        try:
            mode = path.lstat().st_mode
        except FileNotFoundError:
            continue
        if not stat.S_ISDIR(mode) and (
            not stat.S_ISREG(mode) or path.name.endswith(".tmp")
        ):
            continue
        if path.resolve().is_relative_to(directory):
            yield path


def _contained_path(root: Path, path: Path) -> Path:
    if not path.is_relative_to(root):
        raise ValueError("Artifact paths must stay inside the storage directory.")
    current = root
    if current.is_symlink():
        raise ValueError("Artifact paths must not contain symlinks.")
    for part in path.relative_to(root).parts:
        if part == "..":
            if current == root:
                raise ValueError(
                    "Artifact paths must stay inside the storage directory."
                )
            current = current.parent
        else:
            current /= part
            if current.is_symlink():
                raise ValueError("Artifact paths must not contain symlinks.")
    resolved = path.resolve()
    if not resolved.is_relative_to(root):
        raise ValueError("Artifact paths must stay inside the storage directory.")
    return resolved


def _copy(source: Path, destination: Path) -> None:
    mode = source.lstat().st_mode
    if not (stat.S_ISREG(mode) or stat.S_ISDIR(mode)):
        raise ValueError("Artifact sources must be regular files or directories.")
    if destination.is_symlink():
        raise ValueError("Artifact destinations must not be symlinks.")
    source, destination = source.resolve(), destination.resolve()
    if source == destination:
        return
    if stat.S_ISDIR(mode):
        if destination.is_relative_to(source):
            raise ValueError("Cannot copy a directory into itself.")
        destination.mkdir(parents=True, exist_ok=True)
        for path in artifact_paths(source):
            target = _contained_path(
                destination, destination / path.relative_to(source)
            )
            if path.is_dir():
                target.mkdir(parents=True, exist_ok=True)
            else:
                _copy(path, target)
    else:
        destination.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(
            dir=destination.parent,
            prefix=f".{destination.name}.",
            suffix=".tmp",
            delete=False,
        ) as file:
            temporary = Path(file.name)
        try:
            shutil.copyfile(source, temporary)
            temporary.replace(destination)
        except BaseException:
            temporary.unlink(missing_ok=True)
            raise


class LocalStorage(Storage):
    def __init__(self, root: Path) -> None:
        self.root = root.expanduser().resolve()

    def _path(self, key: str) -> Path:
        if "\x00" in key:
            raise ValueError("Artifact paths must not contain NUL bytes.")
        return _contained_path(self.root, self.root / key)

    @staticmethod
    def _key(uri: str) -> str:
        parsed = urlsplit(uri)
        if (
            parsed.scheme != "file"
            or parsed.netloc not in {"", "localhost"}
            or parsed.query
            or parsed.fragment
        ):
            raise ValueError("Local storage requires a local file URI.")
        return url2pathname(parsed.path)

    @override
    def local_path(self, uri: str) -> Path:
        """Return the stored path for direct serving, without following links."""
        return self._path(self._key(uri))

    @override
    async def upload(self, source: Path, key: str) -> str:
        destination = self._path(key)
        await asyncio.to_thread(_copy, source, destination)
        return destination.as_uri() + ("/" if destination.is_dir() else "")

    @override
    async def download(self, uri: str, destination: Path) -> None:
        source = self.local_path(uri)
        await asyncio.to_thread(_copy, source, destination)
