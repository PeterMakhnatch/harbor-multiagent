import hashlib
import itertools
import os
import stat
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field

_DIGEST_CHUNK_SIZE = 65536


class ArtifactManifestEntry(BaseModel):
    source: str
    destination: str
    type: Literal["file", "directory"]
    status: Literal["ok", "failed", "empty", "skipped"]
    service: str | None = None
    """Compose service the artifact was collected from. None means main."""
    exclude: list[str] | None = None
    """Effective directory exclusions. None identifies a legacy manifest."""
    sha256: str | None = None
    size_bytes: int | None = None


def _compute_file_digest(path: Path) -> tuple[str, int]:
    flags = os.O_RDONLY | getattr(os, "O_BINARY", 0)
    if os.name == "posix":
        flags |= os.O_NONBLOCK | getattr(os, "O_NOFOLLOW", 0)
    descriptor = os.open(path, flags)
    try:
        if not stat.S_ISREG(os.fstat(descriptor).st_mode):
            raise OSError(f"Artifact is not a regular file: {path}")
        digest = hashlib.sha256()
        size_bytes = 0
        while chunk := os.read(descriptor, _DIGEST_CHUNK_SIZE):
            digest.update(chunk)
            size_bytes += len(chunk)
        return digest.hexdigest(), size_bytes
    finally:
        os.close(descriptor)


def _raise_walk_error(error: OSError) -> None:
    raise error


def compute_artifact_digest(path: Path) -> tuple[str | None, int | None]:
    try:
        mode = path.lstat().st_mode
        if stat.S_ISLNK(mode):
            return None, None
        if stat.S_ISREG(mode):
            return _compute_file_digest(path)
        if not stat.S_ISDIR(mode):
            return None, None

        digest = hashlib.sha256()
        size_bytes = 0
        for current, dirnames, filenames in os.walk(
            path,
            topdown=True,
            onerror=_raise_walk_error,
            followlinks=False,
        ):
            current_path = Path(current)
            dirnames.sort()
            filenames.sort()
            for name in itertools.chain(dirnames, filenames):
                child = current_path / name
                child_mode = child.lstat().st_mode
                relative = child.relative_to(path).as_posix()
                if stat.S_ISLNK(child_mode):
                    digest.update(os.fsencode(f"L\0{relative}\0{os.readlink(child)}\n"))
                    continue
                if not stat.S_ISREG(child_mode):
                    continue
                file_digest, file_size = _compute_file_digest(child)
                digest.update(
                    os.fsencode(f"F\0{relative}\0{file_size}\0{file_digest}\n")
                )
                size_bytes += file_size
        return digest.hexdigest(), size_bytes
    except OSError:
        return None, None


class ArtifactManifest(BaseModel):
    entries: list[ArtifactManifestEntry] = Field(default_factory=list)

    def to_json_data(self) -> list[dict[str, Any]]:
        return [entry.model_dump(mode="json") for entry in self.entries]
