"""Resolve caller identity through the typed Harbor API client."""

import re
import unicodedata
from typing import Never

import httpx
from harbor_client.validation import ContractError

from harbor.api.client import HarborAPIError, api_error_message, create_client
from harbor.auth.credentials import (
    API_KEY_ENV_VAR,
    API_KEY_PREFIX,
    KeySource,
    delete_stored_credentials,
    read_stored_credentials,
    resolve_api_key,
)
from harbor.auth.errors import (
    STORED_KEY_REJECTED_MESSAGE,
    ApiKeyRejectedError,
    AuthenticationError,
    NotAuthenticatedError,
)


def require_auth_text(value: object, label: str) -> str:
    if (
        not isinstance(value, str)
        or not value
        or value.isspace()
        or re.search(r"[\x00-\x1f\x7f]", value)
    ):
        raise AuthenticationError(f"Invalid {label}.")
    return value


def safe_auth_detail(message: str, credential: str) -> str:
    """Keep useful diagnostics only when the bearer can be redacted verbatim."""
    if re.fullmatch(r"[A-Za-z0-9._~-]+", credential):
        message = message.replace(credential, "[redacted]")
        if API_KEY_PREFIX not in message:
            return message
    return "API request failed (credential details omitted)."


def raise_rejected_credential(
    api_key: str, source: KeySource, error: ApiKeyRejectedError
) -> Never:
    """Apply definitive rejection to the credential that actually made the call."""
    if source == "env":
        raise AuthenticationError(
            f"{error} Check that {API_KEY_ENV_VAR} is valid and has not "
            "been revoked or expired."
        ) from error
    stored = read_stored_credentials()
    if stored is not None and stored.api_key == api_key:
        delete_stored_credentials()
    raise NotAuthenticatedError(STORED_KEY_REJECTED_MESSAGE) from error


async def require_user_id() -> str:
    """Return the API-verified caller ID."""
    resolved = resolve_api_key()
    if resolved is None:
        raise NotAuthenticatedError()
    api_key, source = resolved
    require_auth_text(api_key, "API key")
    try:
        async with create_client(access_token=api_key, require_auth=True) as client:
            identity = await client.account.get()
    except HarborAPIError as exc:
        detail = None if exc.status_code == 401 else api_error_message(exc)
    except (ContractError, httpx.RequestError) as exc:
        detail = str(exc)
    except ValueError:
        detail = "The API returned an invalid response."
    else:
        user_id = getattr(identity, "id", None)
        if user_id is None or user_id == "":
            raise AuthenticationError("Credential verification returned no user ID.")
        user_id = require_auth_text(user_id, "user ID")
        if any(unicodedata.category(char) == "Cc" for char in user_id):
            raise AuthenticationError("Invalid user ID.")
        return user_id
    if detail is None:
        raise_rejected_credential(api_key, source, ApiKeyRejectedError(401))
    raise AuthenticationError(
        f"Credential verification failed: {safe_auth_detail(detail, api_key)}"
    )
