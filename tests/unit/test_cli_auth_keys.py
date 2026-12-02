"""Tests for `harbor auth key` subcommands."""

from __future__ import annotations

from unittest.mock import AsyncMock, patch

import pytest
from typer import Exit

from harbor.auth.credentials import StoredCredentials
from harbor.auth.errors import AuthenticationError
from harbor.auth.flows import AuthStatus
from harbor.cli.auth import list_keys, revoke

ROW = {
    "id": "uuid-1",
    "key_id": "abc123def456",
    "name": "Harbor CLI on host (2026-07-03)",
    "key_prefix": "sk-harbor-abc123def456",
    "last4": "wxyz",
    "created_at": "2026-07-03T10:00:00+00:00",
    "last_used_at": None,
    "expires_at": None,
    "revoked_at": None,
}


class TestKeysList:
    def test_table_renders_all_server_fields_as_literal_text(
        self, capsys, monkeypatch
    ) -> None:
        monkeypatch.setenv("COLUMNS", "200")
        row = {
            **ROW,
            "name": "[bold]name[/bold]",
            "key_prefix": "[bold]prefix[/bold]",
            "last4": "[bold]last[/bold]",
            "created_at": "[bold]created[/bold]",
            "last_used_at": "[bold]used[/bold]",
            "expires_at": "[bold]expiry[/bold]",
        }
        with (
            patch("harbor.auth.keys.list_api_keys", AsyncMock(return_value=[row])),
            patch(
                "harbor.auth.flows.auth_status",
                return_value=AuthStatus(mode="none"),
            ),
        ):
            list_keys()

        output = capsys.readouterr().out
        for field in ("name", "prefix", "last", "created", "used", "expiry"):
            assert f"[bold]{field}[/bold]" in output

    def test_prints_table_with_own_key_marker(self, capsys) -> None:
        with (
            patch(
                "harbor.auth.keys.list_api_keys",
                AsyncMock(return_value=[ROW]),
            ),
            patch(
                "harbor.auth.flows.auth_status",
                return_value=AuthStatus(
                    mode="file", key_prefix="sk-harbor-abc123def456"
                ),
            ),
        ):
            list_keys()

        captured = capsys.readouterr().out
        # Rich wraps/truncates cells to the terminal width, so assert on
        # short, stable fragments rather than full cell contents.
        assert "(this machine)" in captured
        assert "active" in captured
        assert "never" in captured

    def test_revoked_key_status(self, capsys) -> None:
        row = {**ROW, "revoked_at": "2026-07-03T11:00:00+00:00"}
        with (
            patch("harbor.auth.keys.list_api_keys", AsyncMock(return_value=[row])),
            patch(
                "harbor.auth.flows.auth_status",
                return_value=AuthStatus(mode="none"),
            ),
        ):
            list_keys()

        assert "revoked" in capsys.readouterr().out

    def test_expired_key_status(self, capsys) -> None:
        row = {**ROW, "expires_at": "2020-01-01T00:00:00+00:00"}
        with (
            patch("harbor.auth.keys.list_api_keys", AsyncMock(return_value=[row])),
            patch(
                "harbor.auth.flows.auth_status",
                return_value=AuthStatus(mode="none"),
            ),
        ):
            list_keys()

        assert "expired" in capsys.readouterr().out

    def test_not_authenticated_exits_nonzero(self) -> None:
        from typer import Exit

        from harbor.auth.errors import NotAuthenticatedError

        with (
            patch(
                "harbor.auth.keys.list_api_keys",
                AsyncMock(side_effect=NotAuthenticatedError()),
            ),
            pytest.raises(Exit) as exc_info,
        ):
            list_keys()

        assert exc_info.value.exit_code == 1

    def test_no_keys(self, capsys) -> None:
        with (
            patch("harbor.auth.keys.list_api_keys", AsyncMock(return_value=[])),
        ):
            list_keys()

        assert "No API keys found." in capsys.readouterr().out


class TestKeysRevoke:
    @pytest.mark.parametrize(
        "key",
        [
            "",
            "  ",
            "sk-harbor-abc_private-value\x00",
            "sk-harbor-abc_private-value\n",
            "sk-harbor-abc_private-value\x7f",
            "sk-harbor-abc_private-value\x85",
            "sk-harbor-abc_private-value\x9f",
        ],
    )
    def test_invalid_key_rejected_before_normalization(self, key, capsys) -> None:
        with (
            patch("harbor.auth.credentials.normalize_key_reference") as normalize,
            patch("harbor.auth.keys.revoke_api_key", AsyncMock()) as revoke_mock,
            pytest.raises(Exit) as exc_info,
        ):
            revoke(key)

        normalize.assert_not_called()
        revoke_mock.assert_not_called()
        assert exc_info.value.exit_code == 1
        captured = capsys.readouterr()
        assert "Key reference" in captured.err
        assert "private-value" not in captured.out + captured.err

    @pytest.mark.parametrize("key", ["sk-harbor-", "sk-harbor-   _private-value"])
    def test_no_key_id_is_rejected(self, key, capsys) -> None:
        with (
            patch("harbor.auth.credentials.read_stored_credentials") as read_creds,
            patch("harbor.auth.keys.revoke_api_key", AsyncMock()) as revoke_mock,
            pytest.raises(Exit) as exc_info,
        ):
            revoke(key)

        read_creds.assert_not_called()
        revoke_mock.assert_not_called()
        assert exc_info.value.exit_code == 1
        assert "No key id provided" in capsys.readouterr().err

    def test_full_key_not_found_only_prints_public_id(self, capsys) -> None:
        with (
            patch("harbor.auth.credentials.read_stored_credentials", return_value=None),
            patch(
                "harbor.auth.keys.revoke_api_key", AsyncMock(return_value=False)
            ) as revoke_mock,
            pytest.raises(Exit) as exc_info,
        ):
            revoke("sk-harbor-abc_private-value")

        revoke_mock.assert_awaited_once_with("abc")
        assert exc_info.value.exit_code == 1
        captured = capsys.readouterr()
        assert "No active API key matched 'abc'" in captured.out
        assert "private-value" not in captured.out + captured.err

    @pytest.mark.parametrize("stored_key", [True, False])
    def test_revocation_error_redacts_key_from_flow(self, stored_key, capsys) -> None:
        token = "sk-harbor-abc_private-value"
        error = AuthenticationError(f"API rejected {token}")
        stored = StoredCredentials(api_key=token) if stored_key else None
        with (
            patch(
                "harbor.auth.credentials.read_stored_credentials", return_value=stored
            ),
            patch("harbor.auth.flows.logout", AsyncMock(side_effect=error)),
            patch("harbor.auth.keys.revoke_api_key", AsyncMock(side_effect=error)),
            pytest.raises(Exit) as exc_info,
        ):
            revoke(token)

        assert exc_info.value.exit_code == 1
        captured = capsys.readouterr()
        assert "API rejected sk-harbor-abc" in captured.err
        assert "private-value" not in captured.out + captured.err

    def test_revokes_by_key_id(self, capsys) -> None:
        revoke_mock = AsyncMock(return_value=True)
        with (
            patch("harbor.auth.credentials.read_stored_credentials", return_value=None),
            patch("harbor.auth.keys.revoke_api_key", revoke_mock),
        ):
            revoke("abc123def456")

        revoke_mock.assert_awaited_once_with("abc123def456")
        assert "Revoked API key abc123def456." in capsys.readouterr().out

    def test_revokes_by_prefix_and_full_key(self, capsys) -> None:
        revoke_mock = AsyncMock(return_value=True)
        with (
            patch("harbor.auth.credentials.read_stored_credentials", return_value=None),
            patch("harbor.auth.keys.revoke_api_key", revoke_mock),
        ):
            revoke("sk-harbor-abc123def456_secretpart")

        revoke_mock.assert_awaited_once_with("abc123def456")

    def test_not_found_exits_nonzero(self, capsys) -> None:
        with (
            patch("harbor.auth.credentials.read_stored_credentials", return_value=None),
            patch("harbor.auth.keys.revoke_api_key", AsyncMock(return_value=False)),
            pytest.raises(Exit),
        ):
            revoke("nope")

        assert "No active API key matched" in capsys.readouterr().out

    def test_revoking_own_key_logs_out(self, capsys) -> None:
        stored = StoredCredentials(api_key="sk-harbor-abc123def456_secret")
        logout_mock = AsyncMock()
        revoke_mock = AsyncMock()
        with (
            patch(
                "harbor.auth.credentials.read_stored_credentials",
                return_value=stored,
            ),
            patch("harbor.auth.flows.logout", logout_mock),
            patch("harbor.auth.keys.revoke_api_key", revoke_mock),
        ):
            revoke("abc123def456")

        logout_mock.assert_awaited_once()
        revoke_mock.assert_not_awaited()
        assert "now logged out" in capsys.readouterr().out
