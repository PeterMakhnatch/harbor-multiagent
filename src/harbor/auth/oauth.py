"""GitHub OAuth (PKCE) against Supabase GoTrue, via plain HTTP.

Login needs GoTrue for exactly two calls: building the ``/auth/v1/authorize``
URL (with a PKCE challenge) and exchanging the callback code at
``/auth/v1/token?grant_type=pkce``. Both are done here with ``httpx`` — no
GoTrue client, no session objects, no storage adapters. The short-lived access
token from the exchange is used once (to mint a personal API key) and then
discarded via a best-effort sign-out.

Flows that span two requests or invocations (``--no-browser`` +
``--callback-url``, or the viewer's login-url/callback pair) persist the PKCE
verifier in ``~/.harbor/oauth-pending.json`` until the exchange consumes it.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import html
import json
import logging
import math
import os
import secrets
import stat
import time
from dataclasses import dataclass
from pathlib import Path
from typing import TypeGuard
from urllib.parse import parse_qs, urlencode, urlparse

import httpx

from harbor.auth.constants import (
    CALLBACK_PORT,
    LOCAL_CALLBACK_PATH,
    OAUTH_PENDING_PATH,
    SUPABASE_PUBLISHABLE_KEY,
    SUPABASE_REQUEST_TIMEOUT_SECONDS,
    SUPABASE_URL,
    assert_secure_supabase_url,
)
from harbor.auth.credentials import atomic_write_json
from harbor.auth.errors import AuthenticationError, OAuthCallbackError

logger = logging.getLogger(__name__)

# Abandoned login attempts shouldn't leave a verifier lying around forever.
_PENDING_VERIFIER_TTL_SECONDS = 30 * 60
MAX_PENDING_VERIFIER_BYTES = 64 * 1024
_MAX_FUTURE_CLOCK_SKEW_SECONDS = 60.0


def _is_finite_number(value: object) -> TypeGuard[int | float]:
    try:
        return (
            isinstance(value, (int, float))
            and not isinstance(value, bool)
            and math.isfinite(value)
        )
    except OverflowError:
        return False


@dataclass(frozen=True)
class OAuthFlow:
    """An authorize URL plus the PKCE verifier needed to redeem its code."""

    url: str
    code_verifier: str


@dataclass(frozen=True)
class OAuthUser:
    """Result of a successful code exchange."""

    access_token: str
    user_id: str
    user_name: str | None
    email: str | None

    @property
    def display_name(self) -> str:
        return self.user_name or self.email or self.user_id


def build_authorize_url(redirect_to: str) -> OAuthFlow:
    """Return the GitHub authorize URL and its PKCE verifier."""
    code_verifier = secrets.token_urlsafe(48)
    challenge = (
        base64.urlsafe_b64encode(hashlib.sha256(code_verifier.encode()).digest())
        .rstrip(b"=")
        .decode()
    )
    params = {
        "provider": "github",
        "redirect_to": redirect_to,
        "code_challenge": challenge,
        # RFC 7636 value. GoTrue accepts it case-insensitively (its own SDKs
        # send lowercase), but the spec-cased form is the safe one.
        "code_challenge_method": "S256",
    }
    return OAuthFlow(
        url=f"{SUPABASE_URL}/auth/v1/authorize?{urlencode(params)}",
        code_verifier=code_verifier,
    )


def save_pending_verifier(code_verifier: str, path: Path | None = None) -> None:
    """Persist the PKCE verifier for a flow that finishes in another request."""
    atomic_write_json(
        path or OAUTH_PENDING_PATH,
        {"code_verifier": code_verifier, "created_at": time.time()},
    )


def load_pending_verifier(path: Path | None = None) -> str | None:
    """Return and consume the pending PKCE verifier, or ``None``."""
    pending_path = path or OAUTH_PENDING_PATH
    no_follow = getattr(os, "O_NOFOLLOW", 0)
    try:
        if not no_follow and stat.S_ISLNK(pending_path.lstat().st_mode):
            return None
        fd = os.open(
            pending_path,
            os.O_RDONLY
            | getattr(os, "O_NONBLOCK", 0)
            | no_follow
            | getattr(os, "O_BINARY", 0),
        )
        try:
            opened = os.fstat(fd)
            if not stat.S_ISREG(opened.st_mode):
                return None
            raw = bytearray()
            while len(raw) <= MAX_PENDING_VERIFIER_BYTES:
                chunk = os.read(fd, MAX_PENDING_VERIFIER_BYTES + 1 - len(raw))
                if not chunk:
                    break
                raw.extend(chunk)
        finally:
            os.close(fd)
        current = pending_path.lstat()
        if not stat.S_ISREG(current.st_mode) or not os.path.samestat(opened, current):
            return None
        pending_path.unlink()
        if len(raw) > MAX_PENDING_VERIFIER_BYTES:
            return None
        data = json.loads(raw.decode("utf-8"))
    except (OSError, ValueError, RecursionError):
        return None
    if not isinstance(data, dict):
        return None
    verifier = data.get("code_verifier")
    created_at = data.get("created_at")
    if not isinstance(verifier, str) or not verifier:
        return None
    if not _is_finite_number(created_at):
        return None
    now = time.time()
    if (
        now - created_at > _PENDING_VERIFIER_TTL_SECONDS
        or created_at > now + _MAX_FUTURE_CLOCK_SKEW_SECONDS
    ):
        return None
    return verifier


def extract_auth_code(callback_input: str) -> str:
    """Return the authorization code from a pasted callback URL or bare code."""
    callback_input = callback_input.strip()
    if not callback_input:
        raise AuthenticationError("No callback input was provided.")

    if callback_input.startswith("http://") or callback_input.startswith("https://"):
        parsed = urlparse(callback_input)
        query = parse_qs(parsed.query)
        callback_error = query.get("error")
        if callback_error:
            raise AuthenticationError(f"OAuth callback error: {callback_error[0]}")
        auth_codes = query.get("code")
        if not auth_codes:
            raise AuthenticationError(
                "No authorization code found in callback URL. "
                "Paste the full redirect URL shown after sign-in."
            )
        auth_code = auth_codes[0]
        if not auth_code:
            raise AuthenticationError("Authorization code in callback URL was empty.")
        return auth_code
    return callback_input


async def exchange_code(code: str, code_verifier: str) -> OAuthUser:
    """Redeem an authorization *code* for a short-lived GoTrue access token."""
    url = f"{SUPABASE_URL}/auth/v1/token?grant_type=pkce"
    assert_secure_supabase_url(url)
    headers = {
        "apikey": SUPABASE_PUBLISHABLE_KEY,
        "Content-Type": "application/json",
    }
    async with httpx.AsyncClient(
        timeout=SUPABASE_REQUEST_TIMEOUT_SECONDS, follow_redirects=False
    ) as client:
        try:
            response = await client.post(
                url,
                headers=headers,
                json={"auth_code": code, "code_verifier": code_verifier},
            )
        except httpx.RequestError as exc:
            raise AuthenticationError(f"OAuth code exchange failed: {exc}") from exc

    if response.status_code != 200:
        detail = ""
        try:
            body = response.json()
            if isinstance(body, dict):
                detail = body.get("error_description") or body.get("msg") or ""
        except (ValueError, RecursionError):
            pass
        raise AuthenticationError(
            f"OAuth code exchange failed (HTTP {response.status_code})"
            + (f": {detail}" if detail else ".")
        )

    try:
        data = response.json()
    except (ValueError, RecursionError) as exc:
        raise AuthenticationError(
            "OAuth code exchange returned no usable session."
        ) from exc
    if not isinstance(data, dict):
        raise AuthenticationError("OAuth code exchange returned no usable session.")
    access_token = data.get("access_token")
    user = data.get("user")
    if (
        not isinstance(access_token, str)
        or not access_token
        or not isinstance(user, dict)
    ):
        raise AuthenticationError("OAuth code exchange returned no usable session.")
    user_id = user.get("id")
    metadata = user.get("user_metadata")
    if metadata is None:
        metadata = {}
    if not isinstance(user_id, str) or not user_id or not isinstance(metadata, dict):
        raise AuthenticationError("OAuth code exchange returned no usable session.")
    user_name = metadata.get("user_name")
    email = user.get("email")
    return OAuthUser(
        access_token=access_token,
        user_id=user_id,
        user_name=user_name if isinstance(user_name, str) and user_name else None,
        email=email if isinstance(email, str) and email else None,
    )


async def sign_out(access_token: str) -> None:
    """Best-effort closure of only the temporary OAuth login session."""
    url = f"{SUPABASE_URL}/auth/v1/logout"
    assert_secure_supabase_url(url)
    headers = {
        "apikey": SUPABASE_PUBLISHABLE_KEY,
        "Authorization": f"Bearer {access_token}",
    }
    try:
        async with httpx.AsyncClient(timeout=10.0, follow_redirects=False) as client:
            await client.post(url, headers=headers, params={"scope": "local"})
    except httpx.HTTPError as exc:
        logger.debug("Best-effort OAuth sign-out failed: %s", exc)


_FONT_LINK = '<link href="https://fonts.googleapis.com/css2?family=Google+Sans:wght@400;500&display=swap" rel="stylesheet">'
_BODY_STYLE = (
    "font-family:'Google Sans',sans-serif;text-align:center;"
    "display:flex;flex-direction:column;align-items:center;justify-content:center;"
    "min-height:100vh;margin:0;font-size:1.5rem"
)

SUCCESS_HTML = f"""<!DOCTYPE html>
<html><head>{_FONT_LINK}</head>
<body style="{_BODY_STYLE}">
<h1>Authenticated</h1>
<p>You can close this tab and return to the terminal.</p>
</body></html>"""

ERROR_HTML = f"""<!DOCTYPE html>
<html><head>{_FONT_LINK}</head>
<body style="{_BODY_STYLE}">
<h1>Authentication Failed</h1>
<p>{{error}}</p>
</body></html>"""


async def wait_for_callback(timeout: float = 120.0) -> str:
    """Start an ephemeral async server and wait for the OAuth callback.

    Returns the authorization code from the callback URL.
    """
    if not _is_finite_number(timeout) or timeout <= 0:
        raise ValueError("OAuth callback timeout must be a finite positive number.")

    import uvicorn
    from fastapi import FastAPI, Query
    from fastapi.responses import HTMLResponse

    result: dict[str, str | None] = {"code": None, "error": None}
    event = asyncio.Event()

    app = FastAPI()

    @app.get(LOCAL_CALLBACK_PATH)
    async def auth_callback(
        code: str | None = Query(default=None),
        error: str | None = Query(default=None),
    ) -> HTMLResponse:
        if event.is_set():
            return HTMLResponse(
                content=ERROR_HTML.format(error="OAuth callback already received"),
                status_code=400,
            )
        if error:
            result["error"] = error
            event.set()
            return HTMLResponse(
                content=ERROR_HTML.format(error=html.escape(error)), status_code=400
            )
        if code:
            result["code"] = code
            event.set()
            return HTMLResponse(content=SUCCESS_HTML, status_code=200)

        result["error"] = "No authorization code received"
        event.set()
        return HTMLResponse(
            content=ERROR_HTML.format(error="No authorization code received"),
            status_code=400,
        )

    config = uvicorn.Config(
        app,
        host="127.0.0.1",
        port=CALLBACK_PORT,
        log_level="error",
    )
    server = uvicorn.Server(config)

    async def serve() -> None:
        try:
            await server.serve()
        except (Exception, SystemExit) as exc:
            raise OAuthCallbackError(
                f"OAuth callback server on port {CALLBACK_PORT} failed: {exc}"
            ) from exc

    serve_task = asyncio.create_task(serve())
    wait_task = asyncio.create_task(event.wait())
    try:
        done, _ = await asyncio.wait(
            {wait_task, serve_task},
            timeout=timeout,
            return_when=asyncio.FIRST_COMPLETED,
        )
    finally:
        server.should_exit = True
        if wait_task.cancel():
            await asyncio.wait({wait_task})
        await serve_task

    if not done:
        raise OAuthCallbackError(
            "OAuth callback timed out. Please try `harbor auth login` again."
        )
    if not event.is_set():
        raise OAuthCallbackError(
            "OAuth callback server stopped before receiving a callback."
        )

    logger.debug("OAuth callback received")

    if result["error"]:
        raise OAuthCallbackError(f"OAuth callback error: {result['error']}")

    if result["code"] is None:
        raise OAuthCallbackError("No authorization code received from OAuth callback")

    return result["code"]
