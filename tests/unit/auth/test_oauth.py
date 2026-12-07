"""Tests for the plain-httpx PKCE flow against GoTrue."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import os
import time
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import httpx
import pytest
import uvicorn

from harbor.auth import oauth
from harbor.auth.constants import LOCAL_CALLBACK_PATH
from harbor.auth.errors import AuthenticationError, OAuthCallbackError
from harbor.auth.oauth import (
    build_authorize_url,
    exchange_code,
    extract_auth_code,
    load_pending_verifier,
    save_pending_verifier,
    sign_out,
    wait_for_callback,
)


@pytest.mark.asyncio
async def test_sign_out_closes_only_the_login_session(patch_transport):
    requests = []

    def handle(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        assert request.method == "POST"
        assert request.url.path == "/auth/v1/logout"
        assert dict(request.url.params) == {"scope": "local"}
        assert request.headers["authorization"] == "Bearer temporary-login-token"
        return httpx.Response(204)

    patch_transport(handle)
    await sign_out("temporary-login-token")
    assert len(requests) == 1


@pytest.mark.asyncio
async def test_sign_out_transport_failure_remains_best_effort(patch_transport):
    def handle(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("unavailable", request=request)

    patch_transport(handle)
    await sign_out("temporary-login-token")


class TestBuildAuthorizeUrl:
    def test_challenge_is_s256_of_verifier(self) -> None:
        flow = build_authorize_url("http://localhost:1234/auth/callback")
        parsed = urlparse(flow.url)
        query = parse_qs(parsed.query)

        expected = (
            base64.urlsafe_b64encode(
                hashlib.sha256(flow.code_verifier.encode()).digest()
            )
            .rstrip(b"=")
            .decode()
        )
        assert query["code_challenge"] == [expected]
        assert query["code_challenge_method"] == ["S256"]  # RFC 7636 casing
        assert query["provider"] == ["github"]
        assert query["redirect_to"] == ["http://localhost:1234/auth/callback"]
        assert parsed.path.endswith("/auth/v1/authorize")

    def test_verifiers_are_unique(self) -> None:
        first = build_authorize_url("http://localhost/cb")
        second = build_authorize_url("http://localhost/cb")
        assert first.code_verifier != second.code_verifier


class TestPendingVerifier:
    @pytest.mark.parametrize("nofollow_available", [True, False])
    def test_round_trip_consumes_file(
        self, tmp_path: Path, monkeypatch, nofollow_available: bool
    ) -> None:
        path = tmp_path / "oauth-pending.json"
        save_pending_verifier("verifier-abc", path)
        if not nofollow_available:
            monkeypatch.delattr(os, "O_NOFOLLOW", raising=False)
        assert load_pending_verifier(path) == "verifier-abc"
        # Consumed: a second load finds nothing.
        assert load_pending_verifier(path) is None
        assert not path.exists()

    def test_missing_file(self, tmp_path: Path) -> None:
        assert load_pending_verifier(tmp_path / "nope.json") is None

    def test_expired_verifier_is_discarded(self, tmp_path: Path) -> None:
        path = tmp_path / "oauth-pending.json"
        path.write_text(
            json.dumps({"code_verifier": "old", "created_at": time.time() - 3600})
        )
        assert load_pending_verifier(path) is None

    def test_corrupt_file(self, tmp_path: Path) -> None:
        path = tmp_path / "oauth-pending.json"
        path.write_text("{")
        assert load_pending_verifier(path) is None

    @pytest.mark.parametrize("nofollow_available", [True, False])
    def test_symlink_is_rejected_without_consuming_target(
        self, tmp_path: Path, monkeypatch, nofollow_available: bool
    ) -> None:
        target = tmp_path / "target.json"
        save_pending_verifier("secret", target)
        original = target.read_bytes()
        path = tmp_path / "oauth-pending.json"
        path.symlink_to(target)
        if not nofollow_available:
            monkeypatch.delattr(os, "O_NOFOLLOW", raising=False)

        assert load_pending_verifier(path) is None
        assert path.is_symlink()
        assert target.read_bytes() == original

    def test_directory_is_preserved(self, tmp_path: Path) -> None:
        path = tmp_path / "oauth-pending.json"
        path.mkdir()
        child = path / "preserve.txt"
        child.write_text("keep")

        assert load_pending_verifier(path) is None
        assert path.is_dir()
        assert child.read_text() == "keep"

    @pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="requires POSIX FIFO")
    def test_fifo_is_rejected(self, tmp_path: Path, monkeypatch) -> None:
        path = tmp_path / "oauth-pending.json"
        os.mkfifo(path)
        real_open = os.open
        real_path_open = Path.open

        def nonblocking_open(file, flags, *args, **kwargs):
            if file in (path, str(path)):
                assert flags & os.O_NONBLOCK
            return real_open(file, flags, *args, **kwargs)

        def nonblocking_path_open(file, *args, **kwargs):
            assert file != path, "Opening the FIFO with Path.open would block"
            return real_path_open(file, *args, **kwargs)

        monkeypatch.setattr(os, "open", nonblocking_open)
        monkeypatch.setattr(Path, "open", nonblocking_path_open)

        assert load_pending_verifier(path) is None
        assert path.is_fifo()

    @pytest.mark.parametrize("extra_bytes", [0, 1])
    def test_size_limit(self, tmp_path: Path, monkeypatch, extra_bytes: int) -> None:
        monkeypatch.setattr(oauth, "MAX_PENDING_VERIFIER_BYTES", 128)
        path = tmp_path / "oauth-pending.json"
        payload = json.dumps({"code_verifier": "valid", "created_at": time.time()})
        path.write_text(payload.ljust(128 + extra_bytes))

        assert load_pending_verifier(path) == ("valid" if extra_bytes == 0 else None)

    def test_invalid_path_is_rejected(self, tmp_path: Path) -> None:
        path = Path(str(tmp_path / "oauth-pending.json") + "\0")

        assert load_pending_verifier(path) is None

    def test_invalid_utf8_is_rejected(self, tmp_path: Path) -> None:
        path = tmp_path / "oauth-pending.json"
        save_pending_verifier("invalid-byte", path)
        path.write_bytes(path.read_bytes().replace(b"invalid-byte", b"invalid-\xff"))

        assert load_pending_verifier(path) is None

    @pytest.mark.parametrize(
        "timestamp_fields",
        [
            {},
            {"created_at": None},
            {"created_at": True},
            {"created_at": False},
            {"created_at": "1000"},
            {"created_at": float("nan")},
            {"created_at": float("inf")},
            {"created_at": float("-inf")},
            {"created_at": 1061},
        ],
    )
    def test_invalid_timestamp_is_rejected(
        self, tmp_path: Path, monkeypatch, timestamp_fields: dict
    ) -> None:
        monkeypatch.setattr(oauth.time, "time", lambda: 1000)
        path = tmp_path / "oauth-pending.json"
        path.write_text(json.dumps({"code_verifier": "valid", **timestamp_fields}))

        assert load_pending_verifier(path) is None

    @pytest.mark.parametrize(
        ("offset", "expected"),
        [
            (-1800.1, None),
            (-1800, "valid"),
            (0, "valid"),
            (60.0, "valid"),
            (60.1, None),
        ],
    )
    def test_timestamp_boundaries(
        self, tmp_path: Path, monkeypatch, offset: float, expected: str | None
    ) -> None:
        now = 1_700_000_000
        monkeypatch.setattr(oauth.time, "time", lambda: now)
        path = tmp_path / "oauth-pending.json"
        path.write_text(
            json.dumps({"code_verifier": "valid", "created_at": now + offset})
        )

        assert load_pending_verifier(path) == expected


class TestExtractAuthCode:
    def test_bare_code_passes_through(self) -> None:
        assert extract_auth_code("  abc123  ") == "abc123"

    def test_full_callback_url(self) -> None:
        url = "http://localhost:19284/auth/callback?code=xyz&state=1"
        assert extract_auth_code(url) == "xyz"

    def test_url_with_error_raises(self) -> None:
        with pytest.raises(AuthenticationError, match="access_denied"):
            extract_auth_code("https://example.com/cb?error=access_denied")

    def test_url_without_code_raises(self) -> None:
        with pytest.raises(AuthenticationError, match="No authorization code"):
            extract_auth_code("https://example.com/cb?state=1")

    def test_empty_input_raises(self) -> None:
        with pytest.raises(AuthenticationError, match="No callback input"):
            extract_auth_code("   ")


class TestExchangeCode:
    @pytest.mark.asyncio
    async def test_successful_exchange(self, patch_transport) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            assert request.url.params["grant_type"] == "pkce"
            body = json.loads(request.content)
            assert body == {"auth_code": "code-1", "code_verifier": "ver-1"}
            return httpx.Response(
                200,
                json={
                    "access_token": "jwt-abc",
                    "user": {
                        "id": "uuid-1",
                        "email": "alice@example.com",
                        "user_metadata": {"user_name": "alice"},
                    },
                },
            )

        patch_transport(handler)
        user = await exchange_code("code-1", "ver-1")

        assert user.access_token == "jwt-abc"
        assert user.user_id == "uuid-1"
        assert user.user_name == "alice"
        assert user.email == "alice@example.com"
        assert user.display_name == "alice"

    @pytest.mark.asyncio
    async def test_error_response_surfaces_detail(self, patch_transport) -> None:
        patch_transport(
            lambda request: httpx.Response(
                400, json={"error_description": "code expired"}
            )
        )
        with pytest.raises(AuthenticationError, match="code expired"):
            await exchange_code("code-1", "ver-1")

    @pytest.mark.asyncio
    async def test_response_without_user_raises(self, patch_transport) -> None:
        patch_transport(
            lambda request: httpx.Response(200, json={"access_token": "jwt"})
        )
        with pytest.raises(AuthenticationError, match="no usable session"):
            await exchange_code("code-1", "ver-1")

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "content", ["<html>failure</html>", "[]", "null", '"error"', "42"]
    )
    async def test_malformed_http_error(self, patch_transport, content: str) -> None:
        patch_transport(lambda request: httpx.Response(400, content=content))

        with pytest.raises(AuthenticationError, match="HTTP 400"):
            await exchange_code("code-1", "ver-1")

    @pytest.mark.asyncio
    async def test_non_json_success(self, patch_transport) -> None:
        patch_transport(lambda request: httpx.Response(200, content="{"))

        with pytest.raises(AuthenticationError):
            await exchange_code("code-1", "ver-1")

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "payload",
        [
            None,
            [],
            "session",
            {"access_token": None, "user": {"id": "uuid"}},
            {"access_token": "", "user": {"id": "uuid"}},
            {"access_token": 123, "user": {"id": "uuid"}},
            {"access_token": True, "user": {"id": "uuid"}},
            {"access_token": ["jwt"], "user": {"id": "uuid"}},
            {"access_token": "jwt", "user": []},
            {"access_token": "jwt", "user": "uuid"},
            {"access_token": "jwt", "user": {"id": 123}},
            {"access_token": "jwt", "user": {"id": ""}},
            {"access_token": "jwt", "user": {"id": "uuid", "user_metadata": []}},
            {"access_token": "jwt", "user": {"id": "uuid", "user_metadata": 0}},
            {"access_token": "jwt", "user": {"id": "uuid", "user_metadata": "alice"}},
        ],
    )
    async def test_malformed_session(self, patch_transport, payload) -> None:
        patch_transport(
            lambda request: httpx.Response(200, content=json.dumps(payload))
        )

        with pytest.raises(AuthenticationError):
            await exchange_code("code-1", "ver-1")

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("optional_fields", "name", "email"),
        [
            ({}, None, None),
            ({"user_metadata": None, "email": None}, None, None),
            (
                {"user_metadata": {}, "email": "alice@example.com"},
                None,
                "alice@example.com",
            ),
            ({"user_metadata": {"user_name": None}, "email": ""}, None, None),
            ({"user_metadata": {"user_name": 123}, "email": ["alice"]}, None, None),
            ({"user_metadata": {"user_name": "alice"}, "email": True}, "alice", None),
        ],
    )
    async def test_optional_user_fields(
        self,
        patch_transport,
        optional_fields: dict,
        name: str | None,
        email: str | None,
    ) -> None:
        patch_transport(
            lambda request: httpx.Response(
                200,
                json={
                    "access_token": "jwt",
                    "user": {"id": "uuid", **optional_fields},
                },
            )
        )

        user = await exchange_code("code-1", "ver-1")

        assert (user.user_name, user.email) == (name, email)
        assert user.display_name == (name or email or "uuid")


@pytest.mark.asyncio
async def test_oauth_clients_disable_redirects(patch_transport, monkeypatch) -> None:
    requests = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request.url.path)
        return httpx.Response(307, headers={"Location": "/redirected"})

    patch_transport(handler)
    mock_client = httpx.AsyncClient

    def require_no_follow(**kwargs):
        assert kwargs.get("follow_redirects") is False
        return mock_client(**kwargs)

    monkeypatch.setattr(httpx, "AsyncClient", require_no_follow)

    with pytest.raises(AuthenticationError, match="HTTP 307"):
        await exchange_code("code-1", "ver-1")
    await sign_out("temporary-login-token")

    assert requests == ["/auth/v1/token", "/auth/v1/logout"]


@pytest.fixture
def mock_callback_server(monkeypatch):
    def install(serve):
        class MockServer:
            def __init__(self, config):
                self.config = config
                self.shutdown = asyncio.Event()

            @property
            def should_exit(self):
                return self.shutdown.is_set()

            @should_exit.setter
            def should_exit(self, value):
                if value:
                    self.shutdown.set()

            async def serve(self):
                await serve(self.config.app, self.shutdown)

        monkeypatch.setattr(uvicorn, "Server", MockServer)

    return install


class TestWaitForCallback:
    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "timeout",
        [0, -1, True, False, float("nan"), float("inf"), float("-inf"), "1", None],
    )
    async def test_invalid_timeout(self, mock_callback_server, timeout) -> None:
        async def serve(app, shutdown):
            pytest.fail("Server started with an invalid timeout")

        mock_callback_server(serve)

        with pytest.raises(ValueError):
            await asyncio.wait_for(wait_for_callback(timeout=timeout), timeout=1)

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("first", "second", "expected_code", "expected_error"),
        [
            ({"code": "first"}, {"code": "second"}, "first", None),
            ({"code": "first"}, {"error": "second"}, "first", None),
            ({"error": "first"}, {"code": "second"}, None, "first"),
            ({"error": "first"}, {"error": "second"}, None, "first"),
            ({}, {"code": "second"}, None, "No authorization code received"),
        ],
    )
    async def test_first_callback_wins(
        self, mock_callback_server, first, second, expected_code, expected_error
    ) -> None:
        responses = []

        async def serve(app, shutdown):
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://testserver"
            ) as client:
                responses.append(await client.get(LOCAL_CALLBACK_PATH, params=first))
                responses.append(await client.get(LOCAL_CALLBACK_PATH, params=second))
            await shutdown.wait()

        mock_callback_server(serve)

        if expected_error is None:
            assert (
                await asyncio.wait_for(wait_for_callback(), timeout=1) == expected_code
            )
        else:
            with pytest.raises(OAuthCallbackError, match=expected_error):
                await asyncio.wait_for(wait_for_callback(), timeout=1)

        assert len(responses) == 2
        assert responses[0].status_code == (200 if expected_error is None else 400)

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "failure", [None, RuntimeError("startup failed"), SystemExit(1)]
    )
    async def test_early_server_completion(self, mock_callback_server, failure) -> None:
        async def serve(app, shutdown):
            if failure is not None:
                raise failure

        mock_callback_server(serve)

        with pytest.raises(OAuthCallbackError):
            await asyncio.wait_for(wait_for_callback(timeout=120), timeout=1)

    @pytest.mark.asyncio
    async def test_callback_timeout(self, mock_callback_server) -> None:
        stopped = asyncio.Event()

        async def serve(app, shutdown):
            await shutdown.wait()
            stopped.set()

        mock_callback_server(serve)

        with pytest.raises(OAuthCallbackError, match="timed out"):
            await asyncio.wait_for(wait_for_callback(timeout=0.01), timeout=1)

        assert stopped.is_set()

    @pytest.mark.asyncio
    async def test_outer_cancellation(self, mock_callback_server) -> None:
        started = asyncio.Event()
        stopped = asyncio.Event()

        async def serve(app, shutdown):
            started.set()
            try:
                await shutdown.wait()
            finally:
                stopped.set()

        mock_callback_server(serve)
        task = asyncio.create_task(wait_for_callback(timeout=120))
        await asyncio.wait_for(started.wait(), timeout=1)
        task.cancel()

        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(task, timeout=1)

        assert stopped.is_set()
