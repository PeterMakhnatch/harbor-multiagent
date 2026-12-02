"""List the authenticated caller's Harbor organizations through the API."""

from __future__ import annotations

from pydantic import BaseModel, ValidationInfo, field_validator

from harbor.api.client import HarborAPIError, api_error_message, create_client
from harbor.auth.client import raise_rejected_credential, require_auth_text
from harbor.auth.credentials import resolve_api_key
from harbor.auth.errors import ApiKeyRejectedError, AuthenticationError
from harbor.db.types import PublicOrgRole


class Organization(BaseModel):
    """An organization the caller belongs to."""

    name: str
    display_name: str | None = None
    role: PublicOrgRole
    created_at: str | None = None

    @field_validator("name", "role", mode="before")
    @classmethod
    def validate_auth_text(cls, value: str, info: ValidationInfo) -> str:
        return require_auth_text(value, f"Organization {info.field_name}")


async def list_organizations() -> list[Organization]:
    """Return the caller's memberships, preserving membership dates."""
    try:
        async with create_client(require_auth=True) as client:
            rows = [row async for row in client.account.list_organization_memberships()]
    except HarborAPIError as exc:
        resolved = resolve_api_key()
        if exc.status_code == 401 and resolved is not None:
            raise_rejected_credential(*resolved, ApiKeyRejectedError(401))
        raise AuthenticationError(api_error_message(exc)) from exc
    organizations = [
        Organization(
            name=row.name,
            display_name=row.display_name,
            role=row.role,
            created_at=row.membership_created_at,
        )
        for row in rows
    ]
    return sorted(organizations, key=lambda row: row.name.lower())
