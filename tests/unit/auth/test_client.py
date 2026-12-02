import json
import traceback
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest
from harbor_client.validation import ContractError

import harbor.auth.client as auth_client
from harbor.api.client import HarborAPIError
from harbor.auth.errors import (
    ApiKeyRejectedError,
    AuthenticationError,
    NotAuthenticatedError,
)


@pytest.mark.asyncio
async def test_requires_local_credential(monkeypatch):
    monkeypatch.setattr(auth_client, "resolve_api_key", lambda: None)
    with pytest.raises(NotAuthenticatedError):
        await auth_client.require_user_id()


@pytest.mark.asyncio
@pytest.mark.parametrize("user_id", ["verified-user", "  verified-é  "])
async def test_identity_is_verified_by_api(monkeypatch, user_id):
    monkeypatch.setattr(auth_client, "resolve_api_key", lambda: ("opaque-key", "env"))
    sdk = MagicMock()
    sdk.account.get = AsyncMock(return_value=SimpleNamespace(id=user_id))
    sdk.__aenter__ = AsyncMock(return_value=sdk)
    sdk.__aexit__ = AsyncMock(return_value=False)
    factory = MagicMock(return_value=sdk)
    monkeypatch.setattr(auth_client, "create_client", factory)
    assert await auth_client.require_user_id() == user_id
    factory.assert_called_once_with(access_token="opaque-key", require_auth=True)
    sdk.account.get.assert_awaited_once_with()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "identity",
    [
        None,
        SimpleNamespace(),
        SimpleNamespace(id=None),
        SimpleNamespace(id=42),
        SimpleNamespace(id=[]),
        SimpleNamespace(id=""),
        SimpleNamespace(id=" \u2003 "),
        SimpleNamespace(id="user\nid"),
        SimpleNamespace(id="user\x7fid"),
        SimpleNamespace(id="user\u0085id"),
    ],
)
async def test_invalid_verified_identity(monkeypatch, identity):
    monkeypatch.setattr(auth_client, "resolve_api_key", lambda: ("opaque-key", "env"))
    sdk = MagicMock()
    sdk.account.get = AsyncMock(return_value=identity)
    sdk.__aenter__ = AsyncMock(return_value=sdk)
    sdk.__aexit__ = AsyncMock(return_value=False)
    monkeypatch.setattr(auth_client, "create_client", lambda **kwargs: sdk)
    with pytest.raises(AuthenticationError, match="user ID"):
        await auth_client.require_user_id()


def test_auth_text_preserves_opaque_nonblank_values():
    value = "  identity-ñ  "
    assert auth_client.require_auth_text(value, "user ID") == value


@pytest.mark.parametrize("value", [None, 12, "", " \u2003 ", "a\x00b", "a\x7fb"])
def test_auth_text_rejects_invalid_values(value):
    with pytest.raises(AuthenticationError, match="Invalid API key"):
        auth_client.require_auth_text(value, "API key")


def test_safe_auth_detail_redacts_escaped_credentials():
    credential = 'secret"\\\nñ'
    escaped = json.dumps(credential)[1:-1]
    detail = auth_client.safe_auth_detail(
        f"denied: {credential} or {escaped} or {credential!r}", credential
    )
    assert credential not in detail
    assert escaped not in detail
    assert repr(credential)[1:-1] not in detail


@pytest.mark.asyncio
@pytest.mark.parametrize("source", ["env", "file"])
async def test_rejected_credentials_apply_to_resolved_identity(monkeypatch, source):
    monkeypatch.setattr(
        auth_client, "resolve_api_key", lambda: ("rejected-key", source)
    )
    monkeypatch.setattr(
        auth_client,
        "read_stored_credentials",
        lambda: SimpleNamespace(api_key="rejected-key"),
    )
    delete = MagicMock()
    monkeypatch.setattr(auth_client, "delete_stored_credentials", delete)
    sdk = MagicMock()
    sdk.__aenter__ = AsyncMock(return_value=sdk)
    sdk.__aexit__ = AsyncMock(return_value=False)
    sdk.account.get = AsyncMock(
        side_effect=HarborAPIError(
            status_code=401,
            body={"error": {"message": "Rejected rejected-key"}},
        )
    )
    monkeypatch.setattr(auth_client, "create_client", lambda **kwargs: sdk)
    with pytest.raises(AuthenticationError) as caught:
        await auth_client.require_user_id()
    assert isinstance(caught.value, NotAuthenticatedError) == (source == "file")
    assert isinstance(caught.value.__cause__, ApiKeyRejectedError)
    assert caught.value.__cause__.status_code == 401
    assert caught.value.__cause__.__context__ is None
    assert caught.value.__context__ is None
    assert "rejected-key" not in "".join(traceback.format_exception(caught.value))
    assert delete.call_count == (source == "file")


@pytest.mark.asyncio
async def test_transport_failure_preserves_credentials(monkeypatch):
    monkeypatch.setattr(auth_client, "resolve_api_key", lambda: ("opaque-key", "file"))
    delete = MagicMock()
    monkeypatch.setattr(auth_client, "delete_stored_credentials", delete)
    sdk = MagicMock()
    sdk.__aenter__ = AsyncMock(return_value=sdk)
    sdk.__aexit__ = AsyncMock(return_value=False)
    sdk.account.get = AsyncMock(side_effect=httpx.ConnectError("offline"))
    monkeypatch.setattr(auth_client, "create_client", lambda **kwargs: sdk)
    with pytest.raises(AuthenticationError, match="offline"):
        await auth_client.require_user_id()
    delete.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "error, expected",
    [
        (
            HarborAPIError(
                status_code=403,
                body={"error": {"detail": "Forbidden opaque-key"}},
            ),
            "Forbidden",
        ),
        (httpx.ConnectError("offline opaque-key"), "offline"),
        (
            ContractError("response body opaque-key violates the API schema"),
            "API schema",
        ),
        (ValueError("invalid opaque-key"), "invalid response"),
    ],
)
async def test_verification_failure_does_not_expose_credential(
    monkeypatch, error, expected
):
    monkeypatch.setattr(auth_client, "resolve_api_key", lambda: ("opaque-key", "file"))
    delete = MagicMock()
    monkeypatch.setattr(auth_client, "delete_stored_credentials", delete)
    sdk = MagicMock()
    sdk.__aenter__ = AsyncMock(return_value=sdk)
    sdk.__aexit__ = AsyncMock(return_value=False)
    sdk.account.get = AsyncMock(side_effect=error)
    monkeypatch.setattr(auth_client, "create_client", lambda **kwargs: sdk)
    with pytest.raises(AuthenticationError, match=expected) as caught:
        await auth_client.require_user_id()
    assert "opaque-key" not in "".join(traceback.format_exception(caught.value))
    assert caught.value.__cause__ is None
    assert caught.value.__context__ is None
    delete.assert_not_called()


@pytest.mark.asyncio
async def test_malformed_wire_identity_has_safe_contract_diagnostic(
    monkeypatch, patch_transport
):
    monkeypatch.setattr(auth_client, "resolve_api_key", lambda: ("opaque-key", "env"))
    patch_transport(lambda _: httpx.Response(200, json={"id": {"key": "opaque-key"}}))
    with pytest.raises(AuthenticationError, match="API schema") as caught:
        await auth_client.require_user_id()
    assert "opaque-key" not in "".join(traceback.format_exception(caught.value))
    assert caught.value.__context__ is None
