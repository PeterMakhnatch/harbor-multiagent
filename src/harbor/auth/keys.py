"""Mint personal keys and manage their metadata through the generated SDK."""

from __future__ import annotations

from typing import Any

import httpx

from harbor.api.client import HarborAPIError, api_error_message, create_client
from harbor.auth.client import (
    raise_rejected_credential,
    require_auth_text,
    safe_auth_detail,
)
from harbor.auth.credentials import resolve_api_key
from harbor.auth.errors import (
    ApiKeyRejectedError,
    AuthenticationError,
    NotAuthenticatedError,
)


async def mint_api_key(
    user_jwt: str, *, name: str, expires_at: str | None = None
) -> str:
    """Mint once using the explicit OAuth user session, ignoring an env key."""
    require_auth_text(user_jwt, "User JWT")
    body: dict[str, Any] = {"name": require_auth_text(name, "API key name")}
    if expires_at is not None:
        body["expires_at"] = require_auth_text(expires_at, "API key expiry")
    try:
        async with create_client(access_token=user_jwt, require_auth=True) as client:
            result = await client.api_keys.create(
                **body, request_options={"max_retries": 0}
            )
    except HarborAPIError as exc:
        if exc.status_code in (401, 403):
            raise AuthenticationError(
                "Sign-in was not accepted when creating an API key. "
                "Please try `harbor auth login` again."
            ) from None
        message = safe_auth_detail(api_error_message(exc), user_jwt)
        if exc.status_code == 409:
            raise AuthenticationError(
                f"{message} Revoke unused keys with `harbor auth key list` and "
                "`harbor auth key revoke <key>`."
            ) from None
        status = f" (HTTP {exc.status_code})" if exc.status_code is not None else ""
        raise AuthenticationError(
            f"API-key creation failed{status}: {message}"
        ) from None
    except httpx.RequestError as exc:
        raise AuthenticationError(
            f"API-key creation failed: {safe_auth_detail(str(exc), user_jwt)}"
        ) from None
    except ValueError:
        raise AuthenticationError(
            "API-key creation violated the API contract."
        ) from None
    if result is None:
        raise AuthenticationError("API-key creation returned no key.")
    return require_auth_text(result.api_key, "Returned API key")


async def list_api_keys() -> list[dict[str, Any]]:
    """Return all caller-owned key metadata, including expired/revoked keys."""
    try:
        async with create_client(require_auth=True) as client:
            return [
                item.model_dump(mode="json", by_alias=True)
                async for item in client.api_keys.list()
            ]
    except HarborAPIError as exc:
        if exc.status_code == 401:
            raise HarborAPIError(message="API key rejected.", status_code=401) from None
        if exc.status_code is not None:
            raise AuthenticationError(
                f"API-key listing failed (HTTP {exc.status_code})."
            ) from None
        raise AuthenticationError("API-key listing request failed.") from None
    except httpx.RequestError:
        raise AuthenticationError("API-key listing request failed.") from None
    except ValueError:
        raise AuthenticationError(
            "API-key listing violated the API contract."
        ) from None


async def revoke_api_key(key_id: str) -> bool:
    """Revoke a key using the active credential; false means no active match."""
    resolved = resolve_api_key()
    if resolved is None:
        raise NotAuthenticatedError()
    api_key, source = resolved
    try:
        return await revoke_api_key_with_token(api_key, key_id)
    except ApiKeyRejectedError as exc:
        raise_rejected_credential(api_key, source, exc)


async def revoke_api_key_with_token(access_token: str, key_id: str) -> bool:
    """Revoke using an explicit bearer, including the stored Harbor API key.

    Logout and login replacement must authenticate with that stored key even
    when HARBOR_API_KEY names a different user. No token exchange is needed.
    """
    require_auth_text(access_token, "Access token")
    require_auth_text(key_id, "API key ID")
    try:
        async with create_client(
            access_token=access_token, require_auth=True
        ) as client:
            result = await client.api_keys.revoke(key_id=key_id)
    except HarborAPIError as exc:
        if exc.status_code == 401:
            raise ApiKeyRejectedError(exc.status_code) from None
        message = safe_auth_detail(api_error_message(exc), access_token)
        raise AuthenticationError(f"API-key revocation failed: {message}") from None
    except httpx.RequestError as exc:
        message = safe_auth_detail(str(exc), access_token)
        raise AuthenticationError(f"API-key revocation failed: {message}") from None
    except ValueError:
        raise AuthenticationError(
            "API-key revocation violated the API contract."
        ) from None
    if not isinstance(result, bool):
        raise AuthenticationError("API-key revocation returned an invalid response.")
    return result
