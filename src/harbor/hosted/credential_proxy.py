"""Structural hosted proxy models; policy validation belongs to the Hub."""

from __future__ import annotations

import re

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictStr,
    field_serializer,
    field_validator,
)


def _reject_ascii_controls(value: str) -> str:
    if any(ord(character) < 0x20 or ord(character) == 0x7F for character in value):
        raise ValueError("ASCII control characters are not allowed")
    return value


def _validate_match_value(value: str) -> str:
    _reject_ascii_controls(value)
    if not value.strip():
        raise ValueError("value must not be empty or whitespace-only")
    return value


class _ProxyModel(BaseModel):
    model_config = ConfigDict(
        extra="forbid", validate_by_name=True, serialize_by_alias=True
    )


class CredentialProxyPathMatch(_ProxyModel):
    starts_with: StrictStr = Field(alias="startsWith")

    @field_validator("starts_with")
    @classmethod
    def validate_starts_with(cls, value: str) -> str:
        return _validate_match_value(value)


class CredentialProxyMatch(_ProxyModel):
    path: CredentialProxyPathMatch | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    method: list[StrictStr] | None = Field(
        default=None, exclude_if=lambda value: value is None
    )

    @field_validator("method")
    @classmethod
    def validate_methods(cls, methods: list[str] | None) -> list[str] | None:
        if methods is not None:
            for method in methods:
                _validate_match_value(method)
        return methods


class CredentialProxyHeaderTransform(_ProxyModel):
    headers: dict[str, StrictStr] = Field(
        description=(
            "Header templates serialized with spaced ${ NAME[@tag] } references, "
            "without interpolation. "
            "The Hub validates header names, values, and secret references."
        ),
    )

    @field_validator("headers")
    @classmethod
    def validate_headers(cls, headers: dict[str, str]) -> dict[str, str]:
        for name, template in headers.items():
            _reject_ascii_controls(name)
            _reject_ascii_controls(template)
        return headers

    @field_serializer("headers")
    def serialize_headers(self, headers: dict[str, str]) -> dict[str, str]:
        # A transport spelling only: never interpolate values or reject policy.
        # Some perimeter filters reject compact references before the Hub sees them.
        return {
            name: re.sub(
                r"\$\{ *([A-Z][A-Z0-9_]{0,63}(?:@[a-z0-9][a-z0-9_-]{0,63})?) *\}",
                lambda match: "${ " + match[1] + " }",
                template,
            )
            for name, template in headers.items()
        }


class CredentialProxyRule(_ProxyModel):
    match: CredentialProxyMatch = Field(default_factory=CredentialProxyMatch)
    transform: list[CredentialProxyHeaderTransform]


type CredentialProxyConfig = dict[str, list[CredentialProxyRule]]
