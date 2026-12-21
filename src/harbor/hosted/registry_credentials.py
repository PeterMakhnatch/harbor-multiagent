"""Client for the Harbor Hub registry-credentials API (private image pulls).

Uses the generated secrets resource. The API encrypts a Google Artifact
Registry service-account key server-side and stores only the ciphertext.
The plaintext passes through :func:`add_registry_credential` on its way to the API and is never logged or echoed back; list responses
carry metadata plus the SA email fingerprint only.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any
from uuid import UUID

import httpx

from harbor.api.client import HarborAPIError, create_client
from harbor.api.encoding import encode_query
from harbor.hosted.api_errors import (
    has_control_characters,
    hosted_api_failure,
    is_service_account_email,
    replacement_details,
)

# GAR docker hosts only (v1) — keep in sync with registryProviderForHost in
# the registry's _shared/schemas.ts and registry_provider_for_host in SQL.
GAR_HOST_RE = re.compile(r"^[a-z0-9-]+-docker\.pkg\.dev$")

MAX_DISPLAY_NAME_LENGTH = 100
MAX_SERVICE_ACCOUNT_JSON_BYTES = 1 << 20


def _validate_nonblank_field(value: str, field: str) -> None:
    if not isinstance(value, str) or not value.strip():
        raise RuntimeError(f"{field} must be a non-blank string")
    if has_control_characters(value):
        raise RuntimeError(f"{field} must not contain control characters")


def _contains_nul(value: Any) -> bool:
    pending = [value]
    while pending:
        current = pending.pop()
        if isinstance(current, str):
            if "\x00" in current:
                return True
        elif isinstance(current, dict):
            pending.extend(current.keys())
            pending.extend(current.values())
        elif isinstance(current, list):
            pending.extend(current)
    return False


def _reject_json_constant(_value: str) -> None:
    raise ValueError("JSON constants are not supported")


@dataclass(frozen=True)
class RegistryCredential:
    id: str
    provider: str
    registry_host: str
    display_name: str
    fingerprint: str | None
    status: str
    created_at: str | None
    last_used_at: str | None


class RegistryCredentialReplacementRequired(RuntimeError):
    """The caller must confirm replacement of one exact active credential."""

    def __init__(self, credential_id: str, fingerprint: str | None) -> None:
        self.credential_id = credential_id
        self.fingerprint = fingerprint
        identity = f" (identity {fingerprint})" if fingerprint else ""
        super().__init__(f"A credential with this name already exists{identity}.")


def parse_service_account_json(raw: str) -> tuple[str, str]:
    """Structurally validate a GAR service-account key.

    Returns ``(normalized_json, fingerprint)`` where the fingerprint is the SA
    email (the only part safe to display). Checks the key locally so bad pastes
    fail fast and offline; the API re-validates. Raises :class:`ValueError` with a user-facing message.
    """
    if not isinstance(raw, str):
        raise ValueError("service account key must be JSON text")
    byte_length = len(raw)
    if byte_length <= MAX_SERVICE_ACCOUNT_JSON_BYTES and not raw.isascii():
        try:
            byte_length = len(raw.encode("utf-8"))
        except UnicodeEncodeError:
            raise ValueError("service account key must be valid UTF-8") from None
    if byte_length > MAX_SERVICE_ACCOUNT_JSON_BYTES:
        raise ValueError("service account key must be at most 1 MiB in UTF-8")
    if "\x00" in raw:
        raise ValueError("service account key must not contain NUL characters")
    try:
        parsed = json.loads(raw, parse_constant=_reject_json_constant)
    except (ValueError, RecursionError):
        raise ValueError("service account key must be valid JSON") from None
    if not isinstance(parsed, dict):
        raise ValueError("service account key must be a JSON object")
    if r"\u0000" in raw and _contains_nul(parsed):
        raise ValueError("service account key must not contain NUL characters")
    if parsed.get("type") != "service_account":
        raise ValueError('service account key must have "type": "service_account"')
    client_email = parsed.get("client_email")
    if not isinstance(client_email, str) or not is_service_account_email(client_email):
        raise ValueError("service account key has an invalid client_email")
    private_key = parsed.get("private_key")
    if not isinstance(private_key, str) or "PRIVATE KEY" not in private_key:
        raise ValueError("service account key is missing a private_key")
    try:
        normalized = json.dumps(parsed, allow_nan=False)
    except ValueError:
        raise ValueError(
            "service account key must contain only finite numbers"
        ) from None
    except RecursionError:
        raise ValueError("service account key is too deeply nested") from None
    return normalized, client_email


def _credential_from_row(row: dict[str, Any]) -> RegistryCredential:
    return RegistryCredential(
        id=str(row.get("id") or ""),
        provider=str(row.get("provider") or "gar"),
        registry_host=str(row.get("registry_host") or ""),
        display_name=str(row.get("display_name") or ""),
        fingerprint=row.get("fingerprint"),
        status=str(row.get("status") or ""),
        created_at=row.get("created_at"),
        last_used_at=row.get("last_used_at"),
    )


async def add_registry_credential(
    registry_host: str,
    display_name: str,
    service_account_json: str,
    *,
    supersede_credential_id: UUID | str | None = None,
) -> RegistryCredential:
    """Store or rotate a registry secret; only metadata is returned."""
    _validate_nonblank_field(registry_host, "registry_host")
    _validate_nonblank_field(display_name, "display_name")
    body: dict[str, Any] = {
        "registry_host": registry_host,
        "display_name": display_name,
        "service_account_json": service_account_json,
    }
    if supersede_credential_id is not None:
        body["supersede_credential_id"] = str(supersede_credential_id)
    try:
        async with create_client(require_auth=True) as client:
            result = await client.secrets.upsert_registry_credential(**body)
    except HarborAPIError as exc:
        existing = replacement_details(
            exc, problem_type="RegistryCredentialReplacementRequired"
        )
        if existing is not None:
            raise RegistryCredentialReplacementRequired(
                str(existing["id"]), existing.get("fingerprint")
            ) from None
        raise hosted_api_failure("Adding registry secret", exc) from None
    except httpx.RequestError as exc:
        raise hosted_api_failure("Adding registry secret", exc) from None
    return _credential_from_row(result.model_dump(mode="json", by_alias=True))


async def list_registry_credentials(
    *, status: str = "active"
) -> list[RegistryCredential]:
    if not isinstance(status, str) or has_control_characters(status):
        raise RuntimeError("status must not contain control characters")
    try:
        async with create_client(require_auth=True) as client:
            result = await client.secrets.list_registry_credentials(
                **encode_query({"status": status})
            )
    except HarborAPIError as exc:
        raise hosted_api_failure("Listing registry secrets", exc) from None
    except httpx.RequestError as exc:
        raise hosted_api_failure("Listing registry secrets", exc) from None
    return [
        _credential_from_row(item.model_dump(mode="json", by_alias=True))
        for item in result.credentials
    ]


async def delete_registry_credential(
    credential_id: UUID | str,
    *,
    purge: bool = False,
) -> int:
    """Revoke or purge by UUID, preserving display-name resolution at the CLI."""
    if not isinstance(credential_id, (UUID, str)):
        raise RuntimeError("credential_id must be a valid UUID")
    if isinstance(credential_id, str):
        try:
            credential_id = UUID(credential_id)
        except ValueError:
            raise RuntimeError("credential_id must be a valid UUID") from None
    try:
        async with create_client(require_auth=True) as client:
            result = await client.secrets.revoke_registry_credential(
                **encode_query({"credential_id": credential_id, "purge": purge})
            )
    except HarborAPIError as exc:
        raise hosted_api_failure("Deleting registry secret", exc) from None
    except httpx.RequestError as exc:
        raise hosted_api_failure("Deleting registry secret", exc) from None
    affected = result.affected
    if isinstance(affected, bool) or not isinstance(affected, int):
        raise RuntimeError("Deleting registry secret failed: invalid affected count")
    return affected
