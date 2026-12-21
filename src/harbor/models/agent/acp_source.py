from __future__ import annotations

import re
from pathlib import PurePosixPath
from typing import Literal
from urllib.parse import unquote, urlsplit

from pydantic import BaseModel, Field, field_validator

_AGENT_ID_PATTERN = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9._-]{0,98}[A-Za-z0-9])?$")
_SHA256_PATTERN = re.compile(r"[0-9a-f]{64}")
_COMMIT_SHA_PATTERN = re.compile(r"[0-9a-fA-F]{40}(?:[0-9a-fA-F]{24})?")
_CONTROL_CHAR_PATTERN = re.compile(r"[\x00-\x1f\x7f-\x9f]")
_HOST_LABEL = r"\w(?:[\w-]*\w)?"
_REPO_AUTHORITY_PATTERN = re.compile(
    rf"(?:\[[^]]+\]|(?:{_HOST_LABEL}\.)*{_HOST_LABEL}\.?)(?::[0-9]+)?"
)


def _normalize_relative_path(value: str, *, label: str) -> str:
    if (
        not value.strip()
        or _CONTROL_CHAR_PATTERN.search(value)
        or "\\" in value
        or re.match(r"^[A-Za-z]:", value)
    ):
        raise ValueError(f"{label} must be a normalized POSIX relative path")
    path = PurePosixPath(value)
    if path.is_absolute() or ".." in path.parts:
        raise ValueError(f"{label} must remain under the agent source root")
    normalized = path.as_posix()
    if normalized != value or normalized.startswith("./"):
        raise ValueError(f"{label} must be normalized")
    return normalized


class AcpPythonUvRuntime(BaseModel):
    kind: Literal["python-uv"]
    python: Literal["3.12"]
    project: str = "."
    # `uv sync` has no lock-file argument and always consumes
    # `<project>/uv.lock`, so any other value would be validated during
    # staging but ignored at install time.
    lockfile: Literal["uv.lock"] = "uv.lock"
    entrypoint: list[str] = Field(min_length=1, max_length=32)

    @field_validator("project", "lockfile")
    @classmethod
    def validate_paths(cls, value: str, info) -> str:
        return _normalize_relative_path(value, label=info.field_name)

    @field_validator("entrypoint")
    @classmethod
    def validate_entrypoint(cls, value: list[str]) -> list[str]:
        for argument in value:
            if (
                not argument
                or len(argument) > 1024
                or _CONTROL_CHAR_PATTERN.search(argument)
            ):
                raise ValueError(
                    "runtime.entrypoint arguments must be non-empty, "
                    "control-character-free, and at most 1024 characters"
                )
        command = value[0]
        if (
            command in (".", "..")
            or command.startswith("-")
            or command != command.strip()
            or "/" in command
            or "\\" in command
        ):
            raise ValueError(
                "runtime.entrypoint[0] must be a command name resolved from the "
                "project virtual environment"
            )
        return value


class AcpSourceManifest(BaseModel):
    schema_version: Literal[1]
    id: str
    version: str = Field(min_length=1, max_length=100)
    protocol: Literal["acp"]
    runtime: AcpPythonUvRuntime

    model_config = {"extra": "forbid"}

    @field_validator("id")
    @classmethod
    def validate_id(cls, value: str) -> str:
        if not _AGENT_ID_PATTERN.fullmatch(value):
            raise ValueError(
                "manifest id must be a 1-100 character alphanumeric slug using "
                "only '.', '_', or '-' separators"
            )
        return value

    @field_validator("version")
    @classmethod
    def validate_version(cls, value: str) -> str:
        if not value.strip() or _CONTROL_CHAR_PATTERN.search(value):
            raise ValueError("version must be non-blank and free of control characters")
        return value


class AcpAgentSource(BaseModel):
    """Config-supplied git source for a sandboxed ACP agent.

    Travels through ``agent.kwargs.source`` like any other agent option. The
    agent fetches the repository itself with the local user's git credentials.
    A full commit SHA pins the source for reproducible runs; mutable branch and
    tag refs are allowed for local development, resolved at fetch time, and may
    produce different source across runs. Hosted deployments should supply an
    independently verified, immutable source checkout. Repository code is never
    imported or executed on the manager.
    """

    repo_url: str
    ref: str = Field(
        description=(
            "Git ref to fetch. Use a full commit SHA for reproducible runs; "
            "branches and tags are resolved at fetch time."
        )
    )
    source_dir: str = "."
    manifest_path: str = "harbor-agent.json"
    manifest_sha256: str | None = Field(default=None, strict=True)

    model_config = {"extra": "forbid"}

    @field_validator("repo_url")
    @classmethod
    def validate_repo_url(cls, value: str) -> str:
        if (
            len(value) > 512
            or any(char.isspace() for char in value)
            or _CONTROL_CHAR_PATTERN.search(unquote(value))
            or "\\" in value
        ):
            raise ValueError(
                "repo_url must be a whitespace-free URL of at most 512 chars"
            )
        if not (value.startswith("https://") or value.startswith("ssh://")):
            raise ValueError(
                "repo_url must use https:// or ssh:// (file:// and other "
                "transports are not allowed)"
            )
        parsed = urlsplit(value)
        if parsed.username is not None or parsed.password is not None:
            raise ValueError("repo_url must not contain embedded credentials")
        if not _REPO_AUTHORITY_PATTERN.fullmatch(parsed.netloc) or parsed.port == 0:
            raise ValueError("repo_url must contain a valid host and optional port")
        return value

    @field_validator("ref")
    @classmethod
    def validate_ref(cls, value: str) -> str:
        if (
            not value
            or len(value) > 256
            or value.startswith(("-", "+"))
            or any(char.isspace() for char in value)
            or _CONTROL_CHAR_PATTERN.search(value)
            or any(char in value for char in "~^:?*[\\")
            or ".." in value
            or "@{" in value
            or value == "@"
            or value.endswith(".")
            or any(
                not part or part.startswith(".") or part.endswith(".lock")
                for part in value.split("/")
            )
        ):
            raise ValueError(
                "ref must be a valid non-empty git ref or commit that does not "
                "start with '-' or '+'"
            )
        return value.lower() if _COMMIT_SHA_PATTERN.fullmatch(value) else value

    @field_validator("source_dir", "manifest_path")
    @classmethod
    def validate_paths(cls, value: str, info) -> str:
        if info.field_name == "manifest_path" and value == ".":
            raise ValueError(
                "manifest_path must name a file under the agent source root"
            )
        return _normalize_relative_path(value, label=info.field_name)

    @field_validator("manifest_sha256")
    @classmethod
    def validate_manifest_sha256(cls, value: str | None) -> str | None:
        if value is not None and not _SHA256_PATTERN.fullmatch(value):
            raise ValueError("manifest_sha256 must be 64 lowercase hex characters")
        return value

    @property
    def is_pinned_commit(self) -> bool:
        return _COMMIT_SHA_PATTERN.fullmatch(self.ref) is not None
