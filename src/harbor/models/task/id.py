import re
from pathlib import Path, PureWindowsPath

import shortuuid
from pydantic import BaseModel, ConfigDict, field_validator

from harbor.constants import PACKAGE_CACHE_DIR, TASK_CACHE_DIR
from harbor.models.task.step_name import validate_step_name

_CONTROL_CHARACTERS = re.compile(r"[\x00-\x1f\x7f-\x9f]")
_SAFE_DIGEST = re.compile(r"[A-Za-z0-9_-]+")


def _validate_package_component(value: str) -> str:
    try:
        return validate_step_name(value)
    except ValueError:
        raise ValueError(
            f"Package task components must be portable path names: {value!r}"
        ) from None


def normalize_git_task_path(path: Path) -> Path:
    if _CONTROL_CHARACTERS.search(str(path)):
        raise ValueError("Git task paths must not contain control characters")
    if path.anchor or PureWindowsPath(path).anchor or "\\" in path.as_posix():
        raise ValueError("Git task paths must be relative to the repository")

    parts: list[str] = []
    for part in path.parts:
        if PureWindowsPath(part).drive:
            raise ValueError("Git task paths must not contain drive prefixes")
        if part == "..":
            if not parts:
                raise ValueError("Git task paths must stay within the repository")
            parts.pop()
        else:
            if isinstance(path, PureWindowsPath) and not part.rstrip(" ."):
                raise ValueError("Git task paths must stay within the repository")
            parts.append(part)
    return Path(*parts)


class GitTaskId(BaseModel):
    model_config = ConfigDict(frozen=True)

    git_url: str
    git_commit_id: str | None = None
    path: Path

    @field_validator("git_url")
    @classmethod
    def validate_git_url(cls, url: str) -> str:
        if not url.strip() or _CONTROL_CHARACTERS.search(url):
            raise ValueError("Git URL must be non-empty and free of control characters")
        return url

    @field_validator("git_commit_id")
    @classmethod
    def validate_git_commit_id(cls, commit: str | None) -> str | None:
        if commit is not None and _CONTROL_CHARACTERS.search(commit):
            raise ValueError("Git commit ID must not contain control characters")
        return commit

    @field_validator("path")
    @classmethod
    def normalize_path(cls, path: Path) -> Path:
        return normalize_git_task_path(path)

    def get_name(self) -> str:
        return self.path.name

    def get_local_path(self) -> Path:
        return TASK_CACHE_DIR / shortuuid.uuid(str(self)) / self.path.name


class LocalTaskId(BaseModel):
    model_config = ConfigDict(frozen=True)

    path: Path

    def get_name(self) -> str:
        return self.path.expanduser().resolve().name

    def get_local_path(self) -> Path:
        return self.path.expanduser().resolve()


class PackageTaskId(BaseModel):
    model_config = ConfigDict(frozen=True)

    org: str
    name: str
    ref: str | None = (
        None  # tag, revision, or digest (e.g. "latest", "3", "sha256:abc...")
    )

    @field_validator("org", "name")
    @classmethod
    def validate_component(cls, value: str) -> str:
        return _validate_package_component(value)

    def get_name(self) -> str:
        return f"{self.org}/{self.name}"

    def get_local_path(self) -> Path:
        if self.ref is None or not self.ref.startswith("sha256:"):
            raise ValueError(
                "Cannot compute local path without a resolved digest. "
                "Resolve the PackageTaskId first."
            )
        digest = self.ref.removeprefix("sha256:")
        if not _SAFE_DIGEST.fullmatch(digest):
            raise ValueError("Package task digest must contain safe digest characters")
        _validate_package_component(digest)
        path = PACKAGE_CACHE_DIR / self.org / self.name / digest
        try:
            root = PACKAGE_CACHE_DIR.resolve()
            target = path.resolve()
        except (OSError, RuntimeError) as error:
            raise ValueError("Cannot resolve package task cache path") from error
        if target == root or not target.is_relative_to(root):
            raise ValueError("Package task path must stay within the package cache")
        return path
