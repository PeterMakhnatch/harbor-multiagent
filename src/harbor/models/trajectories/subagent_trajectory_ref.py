"""Subagent trajectory reference model for ATIF trajectories."""

import re
from typing import Any
from urllib.parse import unquote, urlsplit

from pydantic import BaseModel, Field, field_validator, model_validator


_CONTROL_CHARACTER = re.compile(r"[\x00-\x1f\x7f]")
_PARENT_COMPONENT = re.compile(r"(?:^(?:[A-Za-z]:)?|[/\\])\.\.(?:$|[/\\])")
_URI_SCHEME = re.compile(r"^([A-Za-z][A-Za-z0-9+.-]*):")
_REMOTE_SCHEMES = {"http", "https", "s3", "gs"}


def _has_control_characters(value: str) -> bool:
    return _CONTROL_CHARACTER.search(value) is not None


def _validate_nonblank_text(value: str) -> None:
    if not value or value.isspace():
        raise ValueError("must not be blank")
    if _has_control_characters(value):
        raise ValueError("must not contain ASCII control characters")


def _validate_no_parent_component(value: str) -> None:
    if _PARENT_COMPONENT.search(value):
        raise ValueError("must not contain parent traversal components")


def _validate_identifier(value: str | None) -> str | None:
    if value is not None:
        _validate_nonblank_text(value)
        _validate_no_parent_component(value)
    return value


def _validate_reference_path(
    value: str, *, max_reference_length: int | None = None
) -> str:
    _validate_nonblank_text(value)
    if value[:5].lower() == "data:" and "," in value:
        return value
    if max_reference_length is not None and len(value) > max_reference_length:
        raise ValueError("exceeds the reference length limit")

    path = value
    scheme_match = _URI_SCHEME.match(value)
    if scheme_match:
        scheme = scheme_match[1].lower()
        if (
            scheme in _REMOTE_SCHEMES
            or scheme == "file"
            or value.startswith("//", scheme_match.end())
        ):
            url = urlsplit(value)
            if scheme in _REMOTE_SCHEMES:
                hostname = url.hostname
                if not hostname or any(char.isspace() for char in hostname):
                    raise ValueError("URL requires a hostname")
            _validate_no_parent_component(url.netloc)
            path = unquote(url.path)
            if _has_control_characters(path):
                raise ValueError("URL path must not contain ASCII control characters")
    _validate_no_parent_component(path)
    return value


def _validate_reference(value: str | None) -> str | None:
    return _validate_reference_path(value) if value is not None else None


class SubagentTrajectoryRef(BaseModel):
    """Reference to a delegated subagent trajectory.

    A subagent reference is resolved by one of two mechanisms:

    1. **Embedded form** — set `trajectory_id` to match the
       `Trajectory.trajectory_id` of an entry in the parent's
       `subagent_trajectories` array.
    2. **File-ref form** — set `trajectory_path` to the location
       (file path, S3 URL, etc.) of an external trajectory file.

    These two mechanisms are the only resolution keys. `session_id`, when
    present on the ref, is **informational only**: it records the run
    identity of the delegated subagent for debug / correlation / cross-
    trajectory search purposes, and MUST NOT be used as a matching key
    (it is run-scoped and MAY collide across siblings — see
    `Trajectory.session_id`). A ref therefore MUST set at least one of
    `trajectory_id` or `trajectory_path`; `session_id` alone is not a
    resolvable reference.
    """

    trajectory_id: str | None = Field(
        default=None,
        description=(
            "Canonical identifier of the delegated subagent trajectory. "
            "Matches `Trajectory.trajectory_id` of an entry in the parent's "
            "`subagent_trajectories` array and is the resolution key for "
            "embedded references. Added in ATIF-v1.7 to provide a document-"
            "unique matching key without overloading `session_id`."
        ),
    )
    session_id: str | None = Field(
        default=None,
        description=(
            "Run identity of the delegated subagent trajectory. Informational "
            "only: recorded so consumers can correlate this ref back to the "
            "subagent's run for debug / search / display purposes. Run-scoped "
            "(see `Trajectory.session_id`) and therefore NOT a valid "
            "resolution key — consumers MUST resolve via `trajectory_id` "
            "(embedded) or `trajectory_path` (external file)."
        ),
    )
    trajectory_path: str | None = Field(
        default=None,
        description=(
            "Location of the complete subagent trajectory as an external "
            "file (file path, S3 URL, database reference, etc.). Resolution "
            "key for file-ref references. When both `trajectory_id` and "
            "`trajectory_path` are set, consumers MAY choose either; "
            "typically `trajectory_id` is preferred when the embedded "
            "trajectory is available in-memory."
        ),
    )
    extra: dict[str, Any] | None = Field(
        default=None,
        description="Custom metadata about the subagent execution",
    )

    model_config = {"extra": "forbid"}

    _validate_identifiers = field_validator("trajectory_id", "session_id")(
        _validate_identifier
    )
    _validate_path = field_validator("trajectory_path")(_validate_reference)

    @model_validator(mode="after")
    def validate_is_resolvable(self) -> "SubagentTrajectoryRef":
        """A ref must be resolvable: set `trajectory_id` or `trajectory_path`.

        `session_id` alone is not sufficient because it is run-scoped and
        MAY collide across siblings (see `Trajectory.session_id`), so it
        cannot unambiguously identify which subagent trajectory a ref
        points at.
        """
        if self.trajectory_id is None and self.trajectory_path is None:
            raise ValueError(
                "SubagentTrajectoryRef must be resolvable: set either "
                "`trajectory_id` (for embedded references) or "
                "`trajectory_path` (for external-file references). "
                "`session_id` alone is not a resolution key — it is "
                "run-scoped and may collide across siblings."
            )
        return self
