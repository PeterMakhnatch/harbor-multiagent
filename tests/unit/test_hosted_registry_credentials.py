import json
from unittest.mock import AsyncMock

import pytest

from harbor.hosted.registry_credentials import (
    MAX_SERVICE_ACCOUNT_JSON_BYTES,
    RegistryCredentialReplacementRequired,
    add_registry_credential,
    delete_registry_credential,
    list_registry_credentials,
    parse_service_account_json,
)

CREDENTIALS_URL = "https://example.invalid/functions/v1/registry-credentials"

SERVICE_ACCOUNT = {
    "type": "service_account",
    "client_email": "puller@project.iam.gserviceaccount.com",
    "private_key": "-----BEGIN PRIVATE KEY-----\nabc\n-----END PRIVATE KEY-----\n",
}


def test_parse_service_account_json_normalizes_and_fingerprints() -> None:
    raw = "\n" + json.dumps(SERVICE_ACCOUNT, indent=2) + "\n"
    normalized, fingerprint = parse_service_account_json(raw)
    assert json.loads(normalized) == SERVICE_ACCOUNT
    assert fingerprint == "puller@project.iam.gserviceaccount.com"


@pytest.mark.parametrize(
    ("raw", "match"),
    [
        ("not json", "valid JSON"),
        ('["a"]', "JSON object"),
        (json.dumps({**SERVICE_ACCOUNT, "type": "user"}), "service_account"),
        (
            json.dumps(
                {k: v for k, v in SERVICE_ACCOUNT.items() if k != "client_email"}
            ),
            "client_email",
        ),
        (
            json.dumps({**SERVICE_ACCOUNT, "private_key": "nope"}),
            "private_key",
        ),
    ],
)
def test_parse_service_account_json_rejects_bad_keys(raw: str, match: str) -> None:
    with pytest.raises(ValueError, match=match):
        parse_service_account_json(raw)


def test_parse_service_account_json_enforces_utf8_byte_limit() -> None:
    base = json.dumps({**SERVICE_ACCOUNT, "padding": ""}, ensure_ascii=False)
    padding_length = MAX_SERVICE_ACCOUNT_JSON_BYTES - len(base.encode("utf-8"))
    at_limit = json.dumps(
        {**SERVICE_ACCOUNT, "padding": "a" * padding_length}, ensure_ascii=False
    )
    assert len(at_limit.encode("utf-8")) == MAX_SERVICE_ACCOUNT_JSON_BYTES
    _, fingerprint = parse_service_account_json(at_limit)
    assert fingerprint == SERVICE_ACCOUNT["client_email"]

    over_limit = json.dumps(
        {**SERVICE_ACCOUNT, "padding": "€" + "a" * (padding_length - 1)},
        ensure_ascii=False,
    )
    assert len(over_limit) <= MAX_SERVICE_ACCOUNT_JSON_BYTES
    assert len(over_limit.encode("utf-8")) > MAX_SERVICE_ACCOUNT_JSON_BYTES
    with pytest.raises(ValueError, match="1 MiB"):
        parse_service_account_json(over_limit)
    with pytest.raises(ValueError, match="1 MiB"):
        parse_service_account_json(" " * (MAX_SERVICE_ACCOUNT_JSON_BYTES + 1))


@pytest.mark.parametrize(
    "raw",
    [
        "\x00" + json.dumps(SERVICE_ACCOUNT),
        json.dumps({**SERVICE_ACCOUNT, "extra": "\x00"}),
        json.dumps({**SERVICE_ACCOUNT, "extra": {"nested": ["\x00"]}}),
        json.dumps({**SERVICE_ACCOUNT, "extra\x00": "value"}),
    ],
)
def test_parse_service_account_json_rejects_raw_and_decoded_nul(raw: str) -> None:
    with pytest.raises(ValueError, match="NUL"):
        parse_service_account_json(raw)


def test_parse_service_account_json_allows_literal_escaped_nul_text() -> None:
    note = r"\u0000"
    normalized, _ = parse_service_account_json(
        json.dumps({**SERVICE_ACCOUNT, "note": note})
    )
    assert json.loads(normalized)["note"] == note


@pytest.mark.parametrize("constant", ["NaN", "Infinity", "-Infinity"])
def test_parse_service_account_json_rejects_overwritten_json_constants(
    constant: str,
) -> None:
    raw = json.dumps(SERVICE_ACCOUNT)[:-1] + f',"extra":{constant},"extra":0' + "}"
    with pytest.raises(ValueError, match="valid JSON"):
        parse_service_account_json(raw)


def test_parse_service_account_json_rejects_float_overflow() -> None:
    raw = json.dumps(SERVICE_ACCOUNT)[:-1] + ',"extra":1e400}'
    with pytest.raises(ValueError, match="finite numbers"):
        parse_service_account_json(raw)


@pytest.mark.parametrize(
    "raw", ["[" * 2000, "[" * 2000 + "]" * 2000], ids=["unterminated", "array"]
)
def test_parse_service_account_json_handles_deep_input(raw: str) -> None:
    with pytest.raises(ValueError, match="service account key must be .*JSON"):
        parse_service_account_json(raw)


def test_parse_service_account_json_rejects_invalid_utf8_surrogate() -> None:
    with pytest.raises(ValueError, match="valid UTF-8") as error:
        parse_service_account_json('"' + "\ud800" + '"')
    assert error.value.__cause__ is None
    assert error.value.__suppress_context__


@pytest.mark.parametrize(
    "client_email",
    [
        "",
        "@example.com",
        "puller@",
        "puller@@example.com",
        "puller @example.com",
        "puller@example .com",
        "puller\n@example.com",
        "puller\u0080@example.com",
    ],
)
def test_parse_service_account_json_rejects_invalid_client_email(
    client_email: str,
) -> None:
    raw = json.dumps({**SERVICE_ACCOUNT, "client_email": client_email})
    with pytest.raises(ValueError, match="client_email"):
        parse_service_account_json(raw)


def test_parse_service_account_json_rejects_whitespace_private_key() -> None:
    raw = json.dumps({**SERVICE_ACCOUNT, "private_key": " \n\t "})
    with pytest.raises(ValueError, match="private_key"):
        parse_service_account_json(raw)


@pytest.fixture
def sdk(monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import MagicMock

    api = MagicMock()
    api.__aenter__.return_value = api
    api.__aexit__.return_value = False
    row = SimpleNamespace(
        model_dump=lambda **kwargs: {
            "id": "credential",
            "provider": "gar",
            "registry_host": "us-docker.pkg.dev",
            "display_name": "selected",
            "fingerprint": "owner@example.com",
            "status": "active",
        }
    )
    api.secrets.upsert_registry_credential = AsyncMock(return_value=row)
    api.secrets.list_registry_credentials = AsyncMock(
        return_value=SimpleNamespace(credentials=[row])
    )
    api.secrets.revoke_registry_credential = AsyncMock(
        return_value=SimpleNamespace(affected=1)
    )
    monkeypatch.setattr(
        "harbor.hosted.registry_credentials.create_client", lambda **kwargs: api
    )
    return api


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("registry_host", ""),
        ("registry_host", " \t "),
        ("registry_host", "us\n-docker.pkg.dev"),
        ("registry_host", "us\x00-docker.pkg.dev"),
        ("registry_host", "us\u0085-docker.pkg.dev"),
        ("display_name", ""),
        ("display_name", " \n "),
        ("display_name", "selected\x7f"),
    ],
)
async def test_native_registry_write_rejects_invalid_metadata_before_api(
    sdk, field: str, value: str
):
    arguments = {
        "registry_host": "us-docker.pkg.dev",
        "display_name": "selected puller",
        "service_account_json": json.dumps(SERVICE_ACCOUNT),
    }
    arguments[field] = value
    with pytest.raises(RuntimeError, match=field):
        await add_registry_credential(**arguments)
    sdk.secrets.upsert_registry_credential.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("status", ["active\n", "act\x00ive", "active\x7f", "\u0085"])
async def test_native_registry_list_rejects_control_status_before_api(sdk, status: str):
    with pytest.raises(RuntimeError, match="status"):
        await list_registry_credentials(status=status)
    sdk.secrets.list_registry_credentials.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("credential_id", ["credential", "", None, True])
async def test_native_registry_delete_rejects_bad_uuid_before_api(sdk, credential_id):
    with pytest.raises(RuntimeError, match="valid UUID"):
        await delete_registry_credential(credential_id)
    sdk.secrets.revoke_registry_credential.assert_not_awaited()


@pytest.mark.asyncio
async def test_native_registry_write_does_not_expose_api_exception_chain(sdk):
    from harbor.api.client import HarborAPIError

    sdk.secrets.upsert_registry_credential.side_effect = HarborAPIError(
        status_code=500,
        body={"echo": json.dumps(SERVICE_ACCOUNT)},
    )
    with pytest.raises(RuntimeError) as error:
        await add_registry_credential(
            "us-docker.pkg.dev", "selected", json.dumps(SERVICE_ACCOUNT)
        )
    assert error.value.__cause__ is None
    assert error.value.__suppress_context__
    assert SERVICE_ACCOUNT["private_key"] not in str(error.value)


@pytest.mark.asyncio
async def test_native_registry_write_preserves_exact_supersession(sdk):
    result = await add_registry_credential(
        "us-docker.pkg.dev",
        "selected",
        json.dumps(SERVICE_ACCOUNT),
        supersede_credential_id="old",
    )
    assert result.fingerprint == "owner@example.com"
    assert sdk.secrets.upsert_registry_credential.await_args.kwargs == {
        "registry_host": "us-docker.pkg.dev",
        "display_name": "selected",
        "service_account_json": json.dumps(SERVICE_ACCOUNT),
        "supersede_credential_id": "old",
    }


@pytest.mark.asyncio
async def test_native_registry_replacement_requires_exact_conflict(sdk):
    from harbor.api.client import HarborAPIError

    sdk.secrets.upsert_registry_credential.side_effect = HarborAPIError(
        status_code=409,
        body={
            "_tag": "RegistryCredentialReplacementRequired",
            "existing": {"id": "old", "fingerprint": "owner@example.com"},
        },
    )
    with pytest.raises(RegistryCredentialReplacementRequired) as error:
        await add_registry_credential(
            "us-docker.pkg.dev", "selected", json.dumps(SERVICE_ACCOUNT)
        )
    assert (
        error.value.credential_id == "old"
        and error.value.fingerprint == "owner@example.com"
    )
    assert error.value.__cause__ is None
    assert error.value.__suppress_context__


@pytest.mark.asyncio
async def test_native_registry_list_and_delete(sdk):
    assert [row.id for row in await list_registry_credentials(status="revoked")] == [
        "credential"
    ]
    sdk.secrets.list_registry_credentials.assert_awaited_once_with(status="revoked")
    credential_id = "123e4567-e89b-12d3-a456-426614174000"
    assert await delete_registry_credential(credential_id, purge=True) == 1
    sdk.secrets.revoke_registry_credential.assert_awaited_once_with(
        credential_id=credential_id, purge="true"
    )


@pytest.mark.asyncio
async def test_native_registry_delete_rejects_boolean_affected(sdk):
    from types import SimpleNamespace

    sdk.secrets.revoke_registry_credential.return_value = SimpleNamespace(affected=True)
    with pytest.raises(RuntimeError, match="affected"):
        await delete_registry_credential("123e4567-e89b-12d3-a456-426614174000")
