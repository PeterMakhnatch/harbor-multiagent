from unittest.mock import AsyncMock, patch

import pytest
from typer import Exit

from harbor.auth.errors import AuthenticationError
from harbor.auth.flows import AuthStatus
from harbor.cli.auth import SSH_ENV_VARS, _is_ssh_session, login, status


class TestAuthStatusCli:
    @pytest.mark.parametrize("valid", [True, False])
    def test_env_key_mode_is_verified(self, valid) -> None:
        from typer import Exit

        verify = AsyncMock(return_value=valid)
        with (
            patch("harbor.auth.flows.auth_status", return_value=AuthStatus(mode="env")),
            patch("harbor.auth.flows.verify_credential", verify),
        ):
            if valid:
                status()
            else:
                with pytest.raises(Exit) as exc_info:
                    status()
                assert exc_info.value.exit_code == 1

        verify.assert_awaited_once()

    def test_prints_not_authenticated_when_logged_out(self, capsys) -> None:
        with patch(
            "harbor.auth.flows.auth_status", return_value=AuthStatus(mode="none")
        ):
            status()

        captured = capsys.readouterr().out
        assert "Not authenticated. Run `harbor auth login`." in captured
        assert "older Harbor version" not in captured

    def test_prints_legacy_hint(self, capsys) -> None:
        with patch(
            "harbor.auth.flows.auth_status",
            return_value=AuthStatus(mode="none", legacy_credentials=True),
        ):
            status()

        captured = capsys.readouterr().out
        assert "Not authenticated" in captured
        assert "older Harbor version" in captured

    def test_prints_not_authenticated_when_key_rejected(self, capsys) -> None:
        with (
            patch(
                "harbor.auth.flows.auth_status",
                return_value=AuthStatus(mode="file", user_name="alice"),
            ),
            patch(
                "harbor.auth.flows.verify_credential",
                AsyncMock(return_value=False),
            ),
        ):
            status()

        captured = capsys.readouterr().out
        assert "Not authenticated. Run `harbor auth login`." in captured

    def test_prints_logged_in_username_and_prefix(self, capsys) -> None:
        with (
            patch(
                "harbor.auth.flows.auth_status",
                return_value=AuthStatus(
                    mode="file",
                    user_name="alice",
                    key_prefix="sk-harbor-abc123",
                ),
            ),
            patch(
                "harbor.auth.flows.verify_credential",
                AsyncMock(return_value=True),
            ),
        ):
            status()

        captured = capsys.readouterr().out
        assert "Logged in as alice" in captured
        assert "sk-harbor-abc123" in captured

    def test_prints_unknown_user_when_metadata_missing(self, capsys) -> None:
        with (
            patch(
                "harbor.auth.flows.auth_status",
                return_value=AuthStatus(mode="file"),
            ),
            patch(
                "harbor.auth.flows.verify_credential",
                AsyncMock(return_value=True),
            ),
        ):
            status()

        captured = capsys.readouterr().out
        assert "Logged in as unknown user" in captured


class TestAuthLoginCli:
    @pytest.mark.parametrize(
        "callback",
        [
            "",
            "   ",
            "https://example.test/?code=private-value\x00",
            "https://example.test/?code=private-value\n",
            "https://example.test/?code=private-value\x7f",
            "https://example.test/?code=private-value\x85",
            "https://example.test/?code=private-value\x9f",
        ],
    )
    def test_rejects_invalid_callback_before_login(self, callback, capsys) -> None:
        with (
            patch("harbor.auth.flows.login", AsyncMock()) as run_login,
            pytest.raises(Exit) as exc_info,
        ):
            login(callback_url=callback)

        run_login.assert_not_called()
        assert exc_info.value.exit_code == 1
        captured = capsys.readouterr()
        assert "--callback-url" in captured.err
        assert "private-value" not in captured.out + captured.err

    def test_rejects_malformed_callback_url_without_echoing_it(self, capsys) -> None:
        with (
            patch("harbor.auth.flows.login", AsyncMock()) as run_login,
            pytest.raises(Exit) as exc_info,
        ):
            login(callback_url="https://[invalid?code=private-value")

        run_login.assert_not_called()
        assert exc_info.value.exit_code == 1
        captured = capsys.readouterr()
        assert "callback URL" in captured.err
        assert "private-value" not in captured.out + captured.err

    @pytest.mark.parametrize(
        "callback", ["code-value", "https://example.test/?code=code-value"]
    )
    def test_passes_valid_callback(self, callback) -> None:
        with patch(
            "harbor.auth.flows.login", AsyncMock(return_value="alice")
        ) as run_login:
            login(no_browser=True, callback_url=callback)

        run_login.assert_awaited_once_with(
            open_browser=False, callback_url=callback, allow_manual=False
        )

    def test_callback_flow_error_does_not_print_query_values(self, capsys) -> None:
        with (
            patch("harbor.auth.flows.finish_login", AsyncMock()) as finish_login,
            pytest.raises(Exit) as exc_info,
        ):
            login(callback_url="https://example.test/?error=private%20detail")

        finish_login.assert_not_called()
        assert exc_info.value.exit_code == 1
        captured = capsys.readouterr()
        output = captured.out + captured.err
        assert "Login failed" in output
        assert "private detail" not in output
        assert "private%20detail" not in output

    def test_callback_exchange_error_does_not_print_code(self, capsys) -> None:
        with (
            patch(
                "harbor.auth.flows.login",
                AsyncMock(
                    side_effect=AuthenticationError("Code rejected: private-value")
                ),
            ),
            pytest.raises(Exit) as exc_info,
        ):
            login(callback_url="private-value")

        assert exc_info.value.exit_code == 1
        captured = capsys.readouterr()
        assert "Login failed" in captured.out
        assert "private-value" not in captured.out + captured.err

    def test_no_callback_preserves_browser_login_guidance(self, capsys) -> None:
        with (
            patch(
                "harbor.auth.flows.login",
                AsyncMock(
                    side_effect=AuthenticationError(
                        "Open https://example.test/authorize then rerun with --callback-url."
                    )
                ),
            ),
            pytest.raises(Exit) as exc_info,
        ):
            login(no_browser=True)

        assert exc_info.value.exit_code == 1
        output = capsys.readouterr().out
        assert "https://example.test/authorize" in output
        assert "--callback-url" in output

    @pytest.mark.parametrize("ssh_env_var", SSH_ENV_VARS)
    def test_disables_browser_in_ssh_session(
        self, ssh_env_var, monkeypatch, capsys
    ) -> None:
        for env_var in SSH_ENV_VARS:
            monkeypatch.delenv(env_var, raising=False)
        monkeypatch.setenv(ssh_env_var, "present")

        with patch(
            "harbor.auth.flows.login",
            AsyncMock(return_value="alice"),
        ) as mock_login:
            login()

        mock_login.assert_awaited_once_with(
            open_browser=False,
            callback_url=None,
            allow_manual=False,
        )
        assert "SSH" in capsys.readouterr().err

    def test_opens_browser_without_ssh_env(self, monkeypatch) -> None:
        for env_var in SSH_ENV_VARS:
            monkeypatch.delenv(env_var, raising=False)

        with patch(
            "harbor.auth.flows.login",
            AsyncMock(return_value="alice"),
        ) as mock_login:
            login()

        mock_login.assert_awaited_once_with(
            open_browser=True,
            callback_url=None,
            allow_manual=False,
        )

    def test_no_browser_disables_browser(self, monkeypatch) -> None:
        for env_var in SSH_ENV_VARS:
            monkeypatch.delenv(env_var, raising=False)

        with patch(
            "harbor.auth.flows.login",
            AsyncMock(return_value="alice"),
        ) as mock_login:
            login(no_browser=True)

        mock_login.assert_awaited_once_with(
            open_browser=False,
            callback_url=None,
            allow_manual=False,
        )

    @pytest.mark.parametrize("ssh_env_var", SSH_ENV_VARS)
    def test_empty_ssh_env_var_is_not_a_ssh_session(
        self, ssh_env_var, monkeypatch
    ) -> None:
        for env_var in SSH_ENV_VARS:
            monkeypatch.delenv(env_var, raising=False)
        monkeypatch.setenv(ssh_env_var, "")

        assert not _is_ssh_session()
