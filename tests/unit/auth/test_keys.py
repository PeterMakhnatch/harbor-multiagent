"""Tests for API-key mint / list / revoke helpers."""

from __future__ import annotations

import json
import traceback

import httpx
import pytest

from harbor.api.client import HarborAPIError
from harbor.auth.errors import AuthenticationError
from harbor.auth.keys import (
    list_api_keys,
    mint_api_key,
    revoke_api_key,
    revoke_api_key_with_token,
)
from tests.unit.api_fixtures import api_response


class TestMintApiKey:
    @pytest.mark.asyncio
    async def test_mints_key(self, patch_transport) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            assert request.headers["authorization"] == "Bearer jwt-1"
            assert "apikey" not in request.headers
            assert json.loads(request.content) == {"name": "my key"}
            return httpx.Response(
                201,
                json=api_response(
                    "apiKeys.create",
                    {"api_key": "sk-harbor-abc_secret", "key_id": "abc"},
                ),
            )

        patch_transport(handler)
        assert await mint_api_key("jwt-1", name="my key") == "sk-harbor-abc_secret"

    @pytest.mark.asyncio
    async def test_sends_expiry_when_given(self, patch_transport) -> None:
        bodies = []

        def handler(request: httpx.Request) -> httpx.Response:
            bodies.append(json.loads(request.content))
            return httpx.Response(
                201, json=api_response("apiKeys.create", {"api_key": "sk-harbor-a_b"})
            )

        patch_transport(handler)
        await mint_api_key("jwt-1", name="k", expires_at="2027-01-01T00:00:00Z")
        assert bodies[0]["expires_at"] == "2027-01-01T00:00:00Z"

    @pytest.mark.asyncio
    async def test_401_raises_clean_error(self, patch_transport) -> None:
        patch_transport(
            lambda request: httpx.Response(
                401,
                headers={"content-type": "application/problem+json"},
                json={
                    "_tag": "Unauthorized",
                    "type": "about:blank",
                    "title": "Unauthorized",
                    "status": 401,
                    "detail": "Sign in",
                },
            )
        )
        with pytest.raises(AuthenticationError, match="harbor auth login"):
            await mint_api_key("jwt-1", name="k")

    @pytest.mark.asyncio
    async def test_key_limit_suggests_revoking(self, patch_transport) -> None:
        patch_transport(
            lambda request: httpx.Response(
                409,
                headers={"content-type": "application/problem+json"},
                json={
                    "_tag": "Conflict",
                    "type": "about:blank",
                    "title": "Conflict",
                    "status": 409,
                    "detail": "You have reached the maximum of 100 active API keys.",
                },
            )
        )
        with pytest.raises(AuthenticationError, match="key revoke"):
            await mint_api_key("jwt-1", name="k")

    @pytest.mark.asyncio
    async def test_400_surfaces_server_message(self, patch_transport) -> None:
        patch_transport(
            lambda request: httpx.Response(
                400,
                headers={"content-type": "application/problem+json"},
                json={
                    "_tag": "BadRequest",
                    "type": "about:blank",
                    "title": "Bad Request",
                    "status": 400,
                    "detail": "name is required",
                },
            )
        )
        with pytest.raises(AuthenticationError, match="name is required"):
            await mint_api_key("jwt-1", name="k")

    @pytest.mark.asyncio
    @pytest.mark.parametrize("value", ["", "  ", "x\nprivate", "x\x7f", 123])
    @pytest.mark.parametrize("field", ["user_jwt", "name", "expires_at"])
    async def test_invalid_input_never_creates_client(self, monkeypatch, field, value):
        monkeypatch.setattr(
            "harbor.auth.keys.create_client",
            lambda **kwargs: pytest.fail("Invalid input reached the API client"),
        )
        arguments = {"user_jwt": "jwt", "name": "my key"}
        arguments[field] = value
        with pytest.raises(AuthenticationError):
            await mint_api_key(**arguments)

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "key",
        [
            None,
            42,
            "",
            "   ",
            "sk-harbor-id_secret\x00",
        ],
    )
    async def test_rejects_invalid_returned_key(self, patch_transport, key):
        patch_transport(
            lambda request: httpx.Response(
                201, json=api_response("apiKeys.create", {"api_key": key})
            )
        )
        with pytest.raises(AuthenticationError, match="(?i)API.key"):
            await mint_api_key("jwt", name="k")

    @pytest.mark.asyncio
    async def test_invalid_response_does_not_disclose_returned_secret(
        self, patch_transport
    ):
        secret = "sk-harbor-id_returned-secret"
        patch_transport(
            lambda request: httpx.Response(
                201, json=api_response("apiKeys.create", {"api_key": [secret]})
            )
        )
        with pytest.raises(AuthenticationError, match="API contract") as error:
            await mint_api_key("jwt", name="k")
        assert secret not in "".join(traceback.format_exception(error.value))

    @pytest.mark.asyncio
    async def test_preserves_opaque_returned_key(self, patch_transport):
        key = "opaque key"
        patch_transport(
            lambda request: httpx.Response(
                201, json=api_response("apiKeys.create", {"api_key": key})
            )
        )
        assert await mint_api_key("jwt", name="k") == key

    @pytest.mark.asyncio
    @pytest.mark.parametrize("status", [400, 401, 409])
    async def test_mint_error_does_not_disclose_jwt(self, patch_transport, status):
        secret = "signed-in-user-jwt"
        minted_key = "sk-harbor-other_returned-secret"
        patch_transport(
            lambda request: httpx.Response(
                status,
                json={"detail": f"Rejected credential {secret} and {minted_key}"},
                headers={"content-type": "application/problem+json"},
            )
        )
        with pytest.raises(AuthenticationError) as error:
            await mint_api_key(secret, name="k")
        rendered = "".join(traceback.format_exception(error.value))
        assert secret not in rendered
        assert minted_key not in rendered

    @pytest.mark.asyncio
    @pytest.mark.parametrize("operation", ["mint", "revoke"])
    async def test_transport_failure_is_sanitized(self, patch_transport, operation):
        secret = "sk-harbor-id_sensitive-token"

        def handler(request):
            raise httpx.ReadError(
                f"Lost connection for Bearer {secret}", request=request
            )

        patch_transport(handler)
        with pytest.raises(AuthenticationError) as error:
            if operation == "mint":
                await mint_api_key(secret, name="k")
            else:
                await revoke_api_key_with_token(secret, "id")
        assert "Lost connection" in str(error.value)
        assert secret not in "".join(traceback.format_exception(error.value))


class TestListApiKeys:
    @pytest.mark.asyncio
    @pytest.mark.parametrize("empty_first_page", [False, True])
    async def test_lists_every_metadata_page(
        self, patch_transport, monkeypatch, empty_first_page
    ):
        credential = ["active-key"]
        monkeypatch.setattr(
            "harbor.api.client.resolve_api_key", lambda: (credential[0], "env")
        )
        seen = []
        authorizations = []

        def handler(request):
            assert request.method == "GET"
            assert request.url.path.endswith("/v1/api-keys")
            authorizations.append(request.headers["authorization"])
            token = request.url.params.get("cursor")
            seen.append(token)
            credential[0] = "rotated-key"
            return httpx.Response(
                200,
                json={
                    "items": api_response(
                        "apiKeys.list",
                        {
                            "items": []
                            if empty_first_page and token is None
                            else [{"key_id": "first" if token is None else "last"}]
                        },
                    )["items"],
                    "next_cursor": "opaque/+=next" if token is None else None,
                    "prev_cursor": None,
                    "total": 1 if empty_first_page else 2,
                },
            )

        patch_transport(handler)
        expected = ["last"] if empty_first_page else ["first", "last"]
        assert [row["key_id"] for row in await list_api_keys()] == expected
        assert seen == [None, "opaque/+=next"]
        assert authorizations == ["Bearer active-key", "Bearer rotated-key"]

    @pytest.mark.asyncio
    @pytest.mark.parametrize("status", [400, 401, 200])
    async def test_later_page_error_does_not_disclose_rotated_key(
        self, patch_transport, monkeypatch, status
    ):
        old_key = "sk-harbor-old_sensitive"
        new_key = "sk-harbor-new_sensitive"
        active_key = [old_key]
        monkeypatch.setattr(
            "harbor.api.client.resolve_api_key", lambda: (active_key[0], "env")
        )

        def handler(request):
            if request.url.params.get("cursor") is None:
                active_key[0] = new_key
                return httpx.Response(
                    200,
                    json=api_response(
                        "apiKeys.list", {"items": [], "next_cursor": "next"}
                    ),
                )
            assert request.headers["authorization"] == f"Bearer {new_key}"
            return httpx.Response(status, json={"detail": f"{old_key} {new_key}"})

        patch_transport(handler)
        error_type = HarborAPIError if status == 401 else AuthenticationError
        with pytest.raises(error_type) as error:
            await list_api_keys()
        if status == 401:
            assert error.value.status_code == 401
        rendered = "".join(traceback.format_exception(error.value))
        assert old_key not in rendered
        assert new_key not in rendered


class TestRevokeApiKey:
    @pytest.mark.asyncio
    async def test_posts_with_explicit_bearer_and_reports_match(
        self, patch_transport
    ) -> None:
        seen = {}

        def handler(request: httpx.Request) -> httpx.Response:
            seen["auth"] = request.headers["authorization"]
            seen["key_id"] = request.url.path.rsplit("/", 2)[-2]
            assert request.method == "POST"
            assert request.url.path.endswith("/v1/api-keys/abc/revoke")
            return httpx.Response(200, json=True)

        patch_transport(handler)

        assert await revoke_api_key_with_token("jwt-stored", "abc") is True
        assert seen["auth"] == "Bearer jwt-stored"
        assert seen["key_id"] == "abc"

    @pytest.mark.asyncio
    async def test_no_match_returns_false(self, patch_transport) -> None:
        patch_transport(lambda request: httpx.Response(200, json=False))
        assert await revoke_api_key_with_token("jwt", "abc") is False

    @pytest.mark.asyncio
    async def test_http_error_raises(self, patch_transport) -> None:
        patch_transport(
            lambda request: httpx.Response(
                403,
                headers={"Content-Type": "application/problem+json"},
                json={
                    "_tag": "Forbidden",
                    "type": "about:blank",
                    "title": "Forbidden",
                    "status": 403,
                    "detail": "HTTP 403 forbidden",
                },
            )
        )
        with pytest.raises(AuthenticationError, match="HTTP 403"):
            await revoke_api_key_with_token("jwt", "abc")

    @pytest.mark.asyncio
    async def test_revoke_api_key_resolves_own_token(
        self, patch_transport, monkeypatch
    ) -> None:
        monkeypatch.setattr(
            "harbor.auth.keys.resolve_api_key",
            lambda: ("jwt-resolved", "env"),
        )
        seen = {}

        def handler(request: httpx.Request) -> httpx.Response:
            seen["auth"] = request.headers["authorization"]
            assert request.method == "POST"
            assert request.url.path.endswith("/v1/api-keys/abc/revoke")
            return httpx.Response(200, json=True)

        patch_transport(handler)

        assert await revoke_api_key("abc") is True
        assert seen["auth"] == "Bearer jwt-resolved"

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "access_token,key_id",
        [
            ("", "id"),
            (" \t", "id"),
            ("secret\r", "id"),
            (123, "id"),
            ("jwt", ""),
            ("jwt", "  "),
            ("jwt", "id\x7f"),
            ("jwt", None),
        ],
    )
    async def test_invalid_input_never_creates_client(
        self, monkeypatch, access_token, key_id
    ):
        monkeypatch.setattr(
            "harbor.auth.keys.create_client",
            lambda **kwargs: pytest.fail("Invalid input reached the API client"),
        )
        with pytest.raises(AuthenticationError):
            await revoke_api_key_with_token(access_token, key_id)

    @pytest.mark.asyncio
    @pytest.mark.parametrize("status", [401, 403, 200])
    async def test_revoke_error_does_not_disclose_key(self, patch_transport, status):
        secret = "sk-harbor-id_sensitive"
        other_key = "sk-harbor-other_additional-secret"
        patch_transport(
            lambda request: httpx.Response(
                status, json={"detail": f"Rejected credential {secret} and {other_key}"}
            )
        )
        with pytest.raises(AuthenticationError) as error:
            await revoke_api_key_with_token(secret, "id")
        rendered = "".join(traceback.format_exception(error.value))
        assert secret not in rendered
        assert other_key not in rendered
