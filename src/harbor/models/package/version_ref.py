"""Version reference parsing for the tag/revision/digest model.

Replaces semantic versioning with three reference types:
- Tags: human-friendly mutable labels (e.g., "latest", "stable")
- Revisions: auto-incrementing integers (e.g., "3")
- Digests: content hash prefixes (e.g., "sha256:abc123")
"""

from typing import override
import re
from enum import Enum

from pydantic import BaseModel, model_validator

__all__ = [
    "RefType",
    "VersionRef",
    "normalize_content_hash",
    "format_content_hash",
]

# Tag constraints: lowercase alphanumeric + hyphens + dots.
# Cannot be a pure integer. Cannot start with "sha256:".
_TAG_PATTERN = re.compile(r"[a-z0-9][a-z0-9.\-]*\Z")
_DIGEST_PATTERN = re.compile(r"sha256:[0-9a-fA-F]+\Z")


class RefType(str, Enum):
    """Type of version reference."""

    TAG = "tag"
    REVISION = "revision"
    DIGEST = "digest"


def _classify_ref(ref: str) -> RefType:
    if not ref:
        raise ValueError("Version reference cannot be empty")

    if any(char.isspace() or ord(char) < 32 or ord(char) == 127 for char in ref):
        raise ValueError(
            f"Version reference cannot contain whitespace or ASCII control characters. Got: {ref!r}"
        )

    if ref.startswith("sha256:"):
        if not _DIGEST_PATTERN.fullmatch(ref):
            raise ValueError(
                "Digest reference must use 'sha256:' followed by one or more "
                f"hexadecimal characters. Got: {ref!r}"
            )
        return RefType.DIGEST

    if ref.isascii() and ref.isdigit():
        return RefType.REVISION

    return RefType.TAG


class VersionRef(BaseModel):
    """Parsed version reference.

    Supports three reference types:
        org/name@latest         -> TagRef("latest")
        org/name@stable         -> TagRef("stable")
        org/name@3              -> RevisionRef(3)
        org/name@sha256:abc123  -> DigestRef("sha256:abc123")
        org/name                -> implicit TagRef("latest")
    """

    type: RefType
    value: str

    @model_validator(mode="after")
    def validate_type_and_value(self) -> "VersionRef":
        expected_type = _classify_ref(self.value)
        if self.type != expected_type:
            raise ValueError(
                f"Version reference value {self.value!r} requires type "
                f"{expected_type.value}, not {self.type.value}"
            )
        return self

    @classmethod
    def parse(cls, ref: str | None) -> "VersionRef":
        """Parse a version reference string.

        Args:
            ref: Raw string after @ in a package reference.
                None or empty defaults to "latest".

        Returns:
            Parsed VersionRef instance.
        """
        if ref is None or ref == "" or ref == "latest":
            return cls(type=RefType.TAG, value="latest")

        return cls(type=_classify_ref(ref), value=ref)

    @property
    def revision(self) -> int:
        """Get the revision number (only valid for REVISION type)."""
        if self.type != RefType.REVISION:
            raise ValueError(f"Cannot get revision from {self.type} ref")
        return int(self.value)

    @override
    def __str__(self) -> str:
        return self.value


def validate_tag(tag: str) -> str:
    """Validate a tag name.

    Tag constraints:
    - Lowercase alphanumeric + hyphens + dots
    - Cannot be a pure integer (those are revisions)
    - Cannot start with "sha256:" (those are digests)

    Args:
        tag: Tag name to validate.

    Returns:
        The validated tag name.

    Raises:
        ValueError: If the tag name is invalid.
    """
    if not tag:
        raise ValueError("Tag name cannot be empty")

    if tag.isascii() and tag.isdigit():
        raise ValueError(
            f"Tag name cannot be a pure integer (would conflict with revision numbers). Got: {tag}"
        )

    if tag.startswith("sha256:"):
        raise ValueError(
            f"Tag name cannot start with 'sha256:' (reserved for digest references). Got: {tag}"
        )

    if not _TAG_PATTERN.fullmatch(tag):
        raise ValueError(
            f"Tag name must be lowercase alphanumeric with hyphens and dots only. Got: {tag}"
        )

    return tag


def normalize_content_hash(raw: str) -> str:
    """Return an unprefixed, lowercase package content digest."""
    if any(ord(char) < 32 or ord(char) == 127 for char in raw):
        raise ValueError("Content hash cannot contain ASCII control characters")

    normalized = raw.strip().lower().removeprefix("sha256:")
    if not normalized:
        raise ValueError("Content hash cannot be empty")
    return normalized


def format_content_hash(raw: str) -> str:
    """Return the canonical user-facing package digest reference."""
    return f"sha256:{normalize_content_hash(raw)}"
