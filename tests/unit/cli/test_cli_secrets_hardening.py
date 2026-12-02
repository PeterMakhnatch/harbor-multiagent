import json
import os
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
from typer.testing import CliRunner

from harbor.cli.secrets import secrets_app
from harbor.hosted.registry_credentials import (
    RegistryCredential,
    RegistryCredentialReplacementRequired,
)
from harbor.hosted.secrets import HostedSecret, SecretReplacementRequired

HOST = "us-east1-docker.pkg.dev"
CREDENTIAL_ID = "12345678-1234-5678-1234-567812345678"
MAX_KEY_FILE_BYTES = 1024 * 1024
MARKUP = "[bold red]INJECTED[/bold red]"
SERVICE_ACCOUNT = {
    "type": "service_account",
    "client_email": "puller@project.iam.gserviceaccount.com",
    "private_key": "dummy PRIVATE KEY material\n",
}


@pytest.fixture(autouse=True)
def _wide_console(monkeypatch) -> None:
    monkeypatch.setattr("harbor.cli.secrets.console._width", 240)


class _ClientContext:
    async def __aenter__(self):
        return object()

    async def __aexit__(self, *_args):
        return False


def _stored_secret(**overrides) -> HostedSecret:
    values = {
        "id": "secret-id",
        "scope": "user",
        "job_id": None,
        "env_var": "API_KEY",
        "provider": "test",
        "value_last4": "cret",
        "status": "active",
        "created_at": "2026-07-15T00:00:00Z",
        "last_used_at": None,
    }
    values.update(overrides)
    return HostedSecret(**values)


def _credential(**overrides) -> RegistryCredential:
    values = {
        "id": CREDENTIAL_ID,
        "provider": "gar",
        "registry_host": HOST,
        "display_name": "test puller",
        "fingerprint": SERVICE_ACCOUNT["client_email"],
        "status": "active",
        "created_at": "2026-07-07T00:00:00+00:00",
        "last_used_at": None,
    }
    values.update(overrides)
    return RegistryCredential(**values)


def _key_file(tmp_path: Path) -> Path:
    path = tmp_path / "sa.json"
    path.write_text(json.dumps(SERVICE_ACCOUNT), encoding="utf-8")
    return path


def _assert_clean_rejection(result, hosted_call: AsyncMock) -> None:
    assert result.exit_code == 1, result.output
    assert isinstance(result.exception, SystemExit)
    hosted_call.assert_not_awaited()


def test_add_secret_rejects_trailing_newline_env_var_before_hosted_call(
    monkeypatch,
) -> None:
    setter = AsyncMock(return_value=_stored_secret())
    monkeypatch.setattr("harbor.hosted.secrets.set_hosted_secret", setter)
    monkeypatch.setenv("API_KEY\n", "secret-value")

    result = CliRunner().invoke(secrets_app, ["add", "API_KEY\n", "--from-env"])

    _assert_clean_rejection(result, setter)
    assert "env var" in result.output


def test_add_secret_rejects_nul_without_disclosing_value(monkeypatch) -> None:
    secret_value = "unique-do-not-print\x00secret-suffix"
    setter = AsyncMock(return_value=_stored_secret())
    monkeypatch.setattr("harbor.hosted.secrets.set_hosted_secret", setter)
    monkeypatch.setattr("getpass.getpass", lambda _prompt: secret_value)

    result = CliRunner().invoke(secrets_app, ["add", "API_KEY"])

    _assert_clean_rejection(result, setter)
    assert secret_value not in result.output


def test_add_secret_rejects_nul_in_label_before_hosted_call(monkeypatch) -> None:
    setter = AsyncMock(return_value=_stored_secret())
    monkeypatch.setattr("harbor.hosted.secrets.set_hosted_secret", setter)
    monkeypatch.setenv("API_KEY", "secret-value")

    result = CliRunner().invoke(
        secrets_app,
        ["add", "API_KEY", "--from-env", "--label", "team\x00label"],
    )

    _assert_clean_rejection(result, setter)
    assert "nul" in result.output.lower()


def test_registry_add_rejects_nul_in_host_before_hosted_call(
    tmp_path: Path, monkeypatch
) -> None:
    added = AsyncMock(return_value=_credential())
    monkeypatch.setattr(
        "harbor.hosted.registry_credentials.add_registry_credential", added
    )

    result = CliRunner().invoke(
        secrets_app,
        ["registry", "add", HOST + "\x00", "--from-file", str(_key_file(tmp_path))],
    )

    _assert_clean_rejection(result, added)
    assert "nul" in result.output.lower()


def test_registry_add_rejects_nul_in_display_name_before_hosted_call(
    tmp_path: Path, monkeypatch
) -> None:
    added = AsyncMock(return_value=_credential())
    monkeypatch.setattr(
        "harbor.hosted.registry_credentials.add_registry_credential", added
    )

    result = CliRunner().invoke(
        secrets_app,
        [
            "registry",
            "add",
            HOST,
            "--name",
            "puller\x00name",
            "--from-file",
            str(_key_file(tmp_path)),
        ],
    )

    _assert_clean_rejection(result, added)
    assert "nul" in result.output.lower()


def test_registry_add_rejects_nul_in_raw_service_account_json(
    tmp_path: Path, monkeypatch
) -> None:
    path = tmp_path / "nul.json"
    raw = json.dumps(SERVICE_ACCOUNT).replace("PRIVATE KEY", "PRIVATE\x00KEY")
    path.write_text(raw, encoding="utf-8")
    added = AsyncMock(return_value=_credential())
    monkeypatch.setattr(
        "harbor.hosted.registry_credentials.add_registry_credential", added
    )

    result = CliRunner().invoke(
        secrets_app,
        ["registry", "add", HOST, "--from-file", str(path)],
    )

    _assert_clean_rejection(result, added)
    assert "nul" in result.output.lower()


def test_registry_delete_rejects_nul_selector_before_hosted_calls(monkeypatch) -> None:
    listed = AsyncMock(return_value=[])
    deleted = AsyncMock(return_value=1)
    monkeypatch.setattr(
        "harbor.hosted.registry_credentials.list_registry_credentials", listed
    )
    monkeypatch.setattr(
        "harbor.hosted.registry_credentials.delete_registry_credential", deleted
    )

    result = CliRunner().invoke(secrets_app, ["registry", "delete", "puller\x00name"])

    assert result.exit_code == 1, result.output
    assert isinstance(result.exception, SystemExit)
    assert "nul" in result.output.lower()
    listed.assert_not_awaited()
    deleted.assert_not_awaited()


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="FIFOs require POSIX")
def test_registry_add_rejects_fifo_without_opening_or_calling_hosted_api(
    tmp_path: Path, monkeypatch
) -> None:
    fifo = tmp_path / "key.fifo"
    os.mkfifo(fifo)
    added = AsyncMock(return_value=_credential())
    monkeypatch.setattr(
        "harbor.hosted.registry_credentials.add_registry_credential", added
    )

    def fail_unbounded_read(*_args, **_kwargs):
        raise AssertionError("FIFO must be rejected before Path.read_text")

    monkeypatch.setattr(Path, "read_text", fail_unbounded_read)
    result = CliRunner().invoke(
        secrets_app,
        ["registry", "add", HOST, "--from-file", str(fifo)],
    )

    _assert_clean_rejection(result, added)
    assert "Error" in result.output


def test_registry_add_rejects_directory_without_calling_hosted_api(
    tmp_path: Path, monkeypatch
) -> None:
    directory = tmp_path / "key-directory"
    directory.mkdir()
    added = AsyncMock(return_value=_credential())
    monkeypatch.setattr(
        "harbor.hosted.registry_credentials.add_registry_credential", added
    )

    result = CliRunner().invoke(
        secrets_app,
        ["registry", "add", HOST, "--from-file", str(directory)],
    )

    _assert_clean_rejection(result, added)
    assert "Error" in result.output


def test_registry_add_rejects_oversized_valid_json_before_hosted_call(
    tmp_path: Path, monkeypatch
) -> None:
    payload = dict(SERVICE_ACCOUNT, padding="")
    payload["padding"] = "x" * (
        MAX_KEY_FILE_BYTES - len(json.dumps(payload).encode("utf-8")) + 1
    )
    path = tmp_path / "oversized.json"
    path.write_text(json.dumps(payload), encoding="utf-8")
    assert path.stat().st_size == MAX_KEY_FILE_BYTES + 1
    added = AsyncMock(return_value=_credential())
    monkeypatch.setattr(
        "harbor.hosted.registry_credentials.add_registry_credential", added
    )

    result = CliRunner().invoke(
        secrets_app,
        ["registry", "add", HOST, "--from-file", str(path)],
    )

    _assert_clean_rejection(result, added)


def test_registry_add_accepts_valid_file_at_size_bound(
    tmp_path: Path, monkeypatch
) -> None:
    payload = dict(SERVICE_ACCOUNT, padding="")
    payload["padding"] = "x" * (
        MAX_KEY_FILE_BYTES - len(json.dumps(payload).encode("utf-8"))
    )
    path = tmp_path / "bounded.json"
    path.write_text(json.dumps(payload), encoding="utf-8")
    assert path.stat().st_size == MAX_KEY_FILE_BYTES
    added = AsyncMock(return_value=_credential())
    monkeypatch.setattr(
        "harbor.hosted.registry_credentials.add_registry_credential", added
    )

    result = CliRunner().invoke(
        secrets_app,
        ["registry", "add", HOST, "--from-file", str(path)],
    )

    assert result.exit_code == 0, result.output
    added.assert_awaited_once()
    assert json.loads(added.await_args.args[2]) == payload


@pytest.mark.parametrize(
    "command",
    [["add", "API_KEY", "--from-env"], ["list"], ["delete", "API_KEY"]],
    ids=["add", "list", "delete"],
)
def test_secret_commands_escape_hosted_error_markup(monkeypatch, command) -> None:
    monkeypatch.setenv("API_KEY", "secret-value")
    for function in (
        "set_hosted_secret",
        "list_hosted_secrets",
        "delete_hosted_secret",
    ):
        monkeypatch.setattr(
            f"harbor.hosted.secrets.{function}",
            AsyncMock(side_effect=RuntimeError(MARKUP)),
        )

    result = CliRunner().invoke(secrets_app, command)

    assert result.exit_code == 1
    assert MARKUP in result.output


@pytest.mark.parametrize(
    "command",
    [
        ["registry", "add", HOST],
        ["registry", "list"],
        ["registry", "delete", CREDENTIAL_ID],
    ],
    ids=["add", "list", "delete"],
)
def test_registry_commands_escape_hosted_error_markup(
    tmp_path: Path, monkeypatch, command
) -> None:
    for function in (
        "add_registry_credential",
        "list_registry_credentials",
        "delete_registry_credential",
    ):
        monkeypatch.setattr(
            f"harbor.hosted.registry_credentials.{function}",
            AsyncMock(side_effect=RuntimeError(MARKUP)),
        )
    if command[1] == "add":
        command = [*command, "--from-file", str(_key_file(tmp_path))]

    result = CliRunner().invoke(secrets_app, command)

    assert result.exit_code == 1
    assert MARKUP in result.output


def test_owner_resolution_escapes_error_markup(monkeypatch) -> None:
    monkeypatch.setattr(
        "harbor.api.client.create_client", lambda **_kwargs: _ClientContext()
    )
    monkeypatch.setattr(
        "harbor.auth.organization_selection.resolve_owner_organization",
        AsyncMock(side_effect=RuntimeError(MARKUP)),
    )

    result = CliRunner().invoke(secrets_app, ["list", "--org", "test-org"])

    assert result.exit_code == 1
    assert MARKUP in result.output


def test_add_secret_escapes_server_returned_env_var(monkeypatch) -> None:
    monkeypatch.setenv("API_KEY", "secret-value")
    monkeypatch.setattr(
        "harbor.hosted.secrets.set_hosted_secret",
        AsyncMock(return_value=_stored_secret(env_var=MARKUP)),
    )

    result = CliRunner().invoke(secrets_app, ["add", "API_KEY", "--from-env"])

    assert result.exit_code == 0, result.output
    assert MARKUP in result.output


def test_list_secrets_escapes_server_returned_fields(monkeypatch) -> None:
    provider = "[italic]PROVIDER[/italic]"
    monkeypatch.setattr(
        "harbor.hosted.secrets.list_hosted_secrets",
        AsyncMock(return_value=[_stored_secret(env_var=MARKUP, provider=provider)]),
    )

    result = CliRunner().invoke(secrets_app, ["list"])

    assert result.exit_code == 0, result.output
    assert MARKUP in result.output
    assert provider in result.output


def test_add_registry_escapes_server_returned_fields(
    tmp_path: Path, monkeypatch
) -> None:
    host_markup = "[cyan]HOST[/cyan]"
    fingerprint_markup = "[dim]FINGERPRINT[/dim]"
    monkeypatch.setattr(
        "harbor.hosted.registry_credentials.add_registry_credential",
        AsyncMock(
            return_value=_credential(
                registry_host=host_markup,
                display_name=MARKUP,
                fingerprint=fingerprint_markup,
            )
        ),
    )

    result = CliRunner().invoke(
        secrets_app,
        ["registry", "add", HOST, "--from-file", str(_key_file(tmp_path))],
    )

    assert result.exit_code == 0, result.output
    assert MARKUP in result.output
    assert host_markup in result.output
    assert fingerprint_markup in result.output


def test_list_registry_escapes_server_returned_fields(monkeypatch) -> None:
    host_markup = "[cyan]HOST[/cyan]"
    fingerprint_markup = "[dim]FINGERPRINT[/dim]"
    monkeypatch.setattr(
        "harbor.hosted.registry_credentials.list_registry_credentials",
        AsyncMock(
            return_value=[
                _credential(
                    registry_host=host_markup,
                    display_name=MARKUP,
                    fingerprint=fingerprint_markup,
                )
            ]
        ),
    )

    result = CliRunner().invoke(secrets_app, ["registry", "list"])

    assert result.exit_code == 0, result.output
    assert MARKUP in result.output
    assert host_markup in result.output
    assert fingerprint_markup in result.output


def test_registry_delete_escapes_unknown_selector_markup(monkeypatch) -> None:
    monkeypatch.setattr(
        "harbor.hosted.registry_credentials.list_registry_credentials",
        AsyncMock(return_value=[]),
    )

    result = CliRunner().invoke(secrets_app, ["registry", "delete", MARKUP])

    assert result.exit_code == 1
    assert MARKUP in result.output


def test_secret_replacement_escapes_server_supplied_last4(monkeypatch) -> None:
    monkeypatch.setenv("API_KEY", "secret-value")
    monkeypatch.setattr(
        "harbor.hosted.secrets.set_hosted_secret",
        AsyncMock(side_effect=SecretReplacementRequired("old-id", MARKUP)),
    )
    monkeypatch.setattr("harbor.cli.secrets.confirm", lambda _message: False)

    result = CliRunner().invoke(secrets_app, ["add", "API_KEY", "--from-env"])

    assert result.exit_code == 0, result.output
    assert MARKUP in result.output


def test_registry_replacement_escapes_dynamic_fields(
    tmp_path: Path, monkeypatch
) -> None:
    fingerprint = "[italic]FINGERPRINT[/italic]"
    monkeypatch.setattr(
        "harbor.hosted.registry_credentials.add_registry_credential",
        AsyncMock(
            side_effect=RegistryCredentialReplacementRequired("old-id", fingerprint)
        ),
    )
    monkeypatch.setattr("harbor.cli.secrets.confirm", lambda _message: False)

    result = CliRunner().invoke(
        secrets_app,
        [
            "registry",
            "add",
            HOST,
            "--name",
            MARKUP,
            "--from-file",
            str(_key_file(tmp_path)),
        ],
    )

    assert result.exit_code == 0, result.output
    assert MARKUP in result.output
    assert fingerprint in result.output
