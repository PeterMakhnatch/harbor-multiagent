import json
import os
import stat
from collections.abc import Callable
from pathlib import Path
from urllib.parse import urlsplit

from pydantic import BaseModel, Field, model_validator

from harbor.models.metric.config import MetricConfig
from harbor.models.task.id import GitTaskId, LocalTaskId, PackageTaskId

_MAX_REGISTRY_BYTES = 32 * 1024 * 1024
_MAX_REGISTRY_DATASETS = 10_000


class DatasetSummary(BaseModel):
    name: str
    version: str | None = None
    description: str = ""
    task_count: int


class DatasetFileInfo(BaseModel):
    path: str  # filename, e.g. "metric.py"
    storage_path: str  # remote path in packages bucket
    content_hash: str  # sha256:...


class DatasetMetadata(BaseModel):
    name: str
    version: str | None = None
    description: str = ""
    task_ids: list[GitTaskId | LocalTaskId | PackageTaskId]
    metrics: list[MetricConfig] = Field(default_factory=list)
    files: list[DatasetFileInfo] = Field(default_factory=list)
    dataset_version_id: str | None = None
    dataset_version_content_hash: str | None = None


class LocalRegistryInfo(BaseModel):
    name: str | None = None
    path: Path


class RemoteRegistryInfo(BaseModel):
    name: str | None = None
    url: str = (
        "https://raw.githubusercontent.com/laude-institute/harbor/main/registry.json"
    )


class RegistryTaskId(BaseModel):
    name: str
    git_url: str | None = None
    git_commit_id: str | None = None
    path: Path

    def to_source_task_id(self) -> GitTaskId | LocalTaskId:
        if self.git_url is not None:
            return GitTaskId(
                git_url=self.git_url,
                git_commit_id=self.git_commit_id,
                path=self.path,
            )
        else:
            return LocalTaskId(path=self.path)

    def get_name(self) -> str:
        return self.name


class DatasetSpec(BaseModel):
    name: str
    version: str
    description: str
    tasks: list[RegistryTaskId]
    metrics: list[MetricConfig] = Field(default_factory=list)


def _read_registry_bytes(read: Callable[[int], bytes], limit: int) -> bytearray:
    data = bytearray()
    while len(data) <= limit:
        chunk = read(min(64 * 1024, limit + 1 - len(data)))
        if not chunk:
            return data
        data.extend(chunk)
    raise ValueError("Registry exceeds maximum size")


def _parse_datasets(data: bytearray) -> list[DatasetSpec]:
    rows = json.loads(data.decode("utf-8"))
    if not isinstance(rows, list):
        raise ValueError("Registry must contain a JSON list")
    if len(rows) > _MAX_REGISTRY_DATASETS:
        raise ValueError("Registry exceeds maximum dataset count")
    return [DatasetSpec.model_validate(row) for row in rows]


class Registry(BaseModel):
    name: str | None = None
    url: str | None = None
    path: Path | None = None
    datasets: list[DatasetSpec]

    @model_validator(mode="after")
    def _validate_source(self) -> "Registry":
        if self.url is None and self.path is None:
            raise ValueError("Either url or path must be provided")

        if self.url is not None and self.path is not None:
            raise ValueError("Only one of url or path can be provided")

        return self

    @classmethod
    def from_url(cls, url: str) -> "Registry":
        import requests

        parts = urlsplit(url)
        if parts.scheme not in ("http", "https") or not parts.netloc:
            raise ValueError("Registry URL must be an HTTP(S) URL with a host")

        response = requests.get(url, timeout=60, stream=True)
        try:
            response.raise_for_status()
            data = _read_registry_bytes(
                lambda size: response.raw.read(size, decode_content=True),
                _MAX_REGISTRY_BYTES,
            )
        finally:
            response.close()

        return cls(url=url, datasets=_parse_datasets(data))

    @classmethod
    def from_path(cls, path: Path) -> "Registry":
        original = os.lstat(path)
        if not stat.S_ISREG(original.st_mode):
            raise ValueError("Registry path must be a regular file")
        if original.st_size > _MAX_REGISTRY_BYTES:
            raise ValueError("Registry exceeds maximum size")

        fd = os.open(
            path,
            os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0),
        )
        try:
            current = os.fstat(fd)
            if not stat.S_ISREG(current.st_mode) or not os.path.samestat(
                original, current
            ):
                raise ValueError("Registry path changed while opening")
            if current.st_size > _MAX_REGISTRY_BYTES:
                raise ValueError("Registry exceeds maximum size")
            data = _read_registry_bytes(lambda size: os.read(fd, size), current.st_size)
        finally:
            os.close(fd)

        return cls(path=path, datasets=_parse_datasets(data))
