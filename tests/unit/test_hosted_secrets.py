import traceback
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from tests.unit.artifact_fixtures import pager

from harbor.hosted.secrets import (
    SecretReplacementRequired,
    delete_hosted_secret,
    list_hosted_secrets,
    set_hosted_secret,
)

SECRETS_URL = "https://example.invalid/functions/v1/secrets"


@pytest.fixture
def sdk(monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import MagicMock

    api = MagicMock()
    api.__aenter__.return_value = api
    api.__aexit__.return_value = False
    api.account.list_organization_memberships = pager(
        [SimpleNamespace(kind="personal", id="personal-org")]
    )
    api.jobs.get_sharing = AsyncMock(
        return_value=SimpleNamespace(owner_organization=SimpleNamespace(id="job-org"))
    )
    api.secrets.upsert = AsyncMock(
        return_value=SimpleNamespace(
            model_dump=lambda **kwargs: {
                "id": "secret-id",
                "scope": "user",
                "job_id": None,
                "env_var": "PRIVATE_TOKEN",
                "label": "provider",
                "value_last4": "last",
                "status": "active",
            }
        )
    )
    api.secrets.revoke = AsyncMock(return_value=SimpleNamespace(affected=1))
    monkeypatch.setattr("harbor.hosted.secrets.create_client", lambda **kwargs: api)
    return api


@pytest.mark.asyncio
@pytest.mark.parametrize("scope", ["personal", "organization", "job"])
async def test_native_secret_write_resolves_owner_and_preserves_exact_supersession(
    sdk, scope
):
    owner_id, job_id = uuid4(), uuid4()
    kwargs = (
        {"org_id": owner_id}
        if scope == "organization"
        else {"job_id": job_id}
        if scope == "job"
        else {}
    )
    result = await set_hosted_secret(
        "_PRIVATE_TOKEN",
        "secret-value",
        provider="provider",
        supersede_secret_id="exact-old-id",
        **kwargs,
    )
    assert result.value_last4 == "last" and result.provider == "provider"
    values = sdk.secrets.upsert.await_args.kwargs
    assert values["env_var"] == "_PRIVATE_TOKEN"
    assert values["organization_id"] == (
        str(owner_id)
        if scope == "organization"
        else "job-org"
        if scope == "job"
        else "personal-org"
    )
    assert (
        values["value"] == "secret-value"
        and values["supersede_secret_id"] == "exact-old-id"
    )
    assert values["tag"] == "default" and values["label"] == "provider"
    if scope == "job":
        assert values["scope"] == "job" and values["job_id"] == str(job_id)
        sdk.jobs.get_sharing.assert_awaited_once_with(job_id=str(job_id))
        sdk.jobs.get.assert_not_called()


@pytest.mark.asyncio
async def test_native_secret_replacement_requires_exact_conflict(sdk):
    from harbor.api.client import HarborAPIError

    secret = "secret-value"
    sdk.secrets.upsert.side_effect = HarborAPIError(
        status_code=409,
        body={
            "_tag": "SecretReplacementRequired",
            "existing": {
                "id": "old",
                "value_last4": "last",
                "value": secret,
                "private": "unreviewed-metadata",
            },
        },
    )
    with pytest.raises(SecretReplacementRequired) as error:
        await set_hosted_secret("PRIVATE_TOKEN", secret)
    assert error.value.secret_id == "old" and error.value.last4 == "last"
    assert error.value.__suppress_context__
    rendered = "".join(traceback.format_exception(error.value))
    assert secret not in rendered and "unreviewed-metadata" not in rendered
    assert "ending in last" in rendered


@pytest.mark.asyncio
async def test_native_secret_delete_forwards_purge_and_owner(sdk):
    assert await delete_hosted_secret("PRIVATE_TOKEN", org_id="owner", purge=True) == 1
    sdk.secrets.revoke.assert_awaited_once_with(
        organization_id="owner", env_var="PRIVATE_TOKEN", tag="default", purge=True
    )


@pytest.mark.asyncio
async def test_native_secret_list_collects_async_pager_and_filters_scope(sdk):
    from types import SimpleNamespace

    def row(scope):
        return SimpleNamespace(
            scope=scope,
            model_dump=lambda **kwargs: {
                "id": scope,
                "scope": scope,
                "env_var": "PRIVATE_TOKEN",
                "status": "active",
            },
        )

    async def items(**kwargs):
        yield row("user")
        yield row("job")

    sdk.secrets.list.side_effect = items
    assert [r.id for r in await list_hosted_secrets(scope="job")] == ["job"]
    assert sdk.secrets.list.call_args.kwargs == {"status_filter": "active"}


@pytest.mark.asyncio
async def test_job_secret_requires_readable_owner_before_write(sdk):
    from types import SimpleNamespace

    sdk.jobs.get_sharing.return_value = SimpleNamespace(owner_organization=None)
    with pytest.raises(RuntimeError, match="owner organization"):
        await set_hosted_secret("PRIVATE_TOKEN", "secret-value", job_id=uuid4())
    sdk.secrets.upsert.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "env_var",
    [
        "",
        "lower",
        "1TOKEN",
        "PRIVATE-TOKEN",
        "PRIVATE TOKEN",
        "PRIVATE_TOKEN\n",
        "É_TOKEN",
        "PRIVATE\x00TOKEN",
        "PRIVATE\x7fTOKEN",
    ],
)
async def test_secret_writes_reject_invalid_env_vars_before_client_calls(sdk, env_var):
    with pytest.raises(RuntimeError, match="env_var"):
        await set_hosted_secret(env_var, "secret-value")
    with pytest.raises(RuntimeError, match="env_var"):
        await delete_hosted_secret(env_var)
    sdk.secrets.upsert.assert_not_awaited()
    sdk.secrets.revoke.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("secret", ["\x00", "secret-part\x00secret-suffix"])
async def test_secret_write_rejects_nul_without_exposing_value(sdk, secret):
    with pytest.raises(RuntimeError, match="NUL") as error:
        await set_hosted_secret("PRIVATE_TOKEN", secret)
    assert secret not in str(error.value)
    sdk.secrets.upsert.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "provider",
    ["provider\x00", "provider\n", "provider\x1f", "provider\x7f", "provider\x85"],
)
async def test_secret_write_rejects_provider_controls_before_client_calls(
    sdk, provider
):
    with pytest.raises(RuntimeError, match="provider"):
        await set_hosted_secret("PRIVATE_TOKEN", "secret-value", provider=provider)
    sdk.secrets.upsert.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "status", ["active\x00", "active\n", "active\x1f", "active\x7f", "active\x85"]
)
async def test_secret_list_rejects_status_controls_before_client_calls(sdk, status):
    with pytest.raises(RuntimeError, match="status"):
        await list_hosted_secrets(status=status)
    sdk.secrets.list.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("failure_kind", ["api", "transport"])
async def test_secret_write_failures_hide_secret_bearing_exception_chains(
    sdk, failure_kind
):
    import httpx
    from harbor.api.client import HarborAPIError

    secret = "secret-value"
    sdk.secrets.upsert.side_effect = (
        HarborAPIError(status_code=500, body={"detail": secret})
        if failure_kind == "api"
        else httpx.RequestError(secret)
    )
    with pytest.raises(RuntimeError) as error:
        await set_hosted_secret("PRIVATE_TOKEN", secret)
    assert error.value.__suppress_context__
    assert secret not in "".join(traceback.format_exception(error.value))


@pytest.mark.asyncio
@pytest.mark.parametrize("operation", ["list", "delete"])
async def test_secret_list_and_delete_failures_hide_sdk_exception_chains(
    sdk, operation
):
    from harbor.api.client import HarborAPIError

    authorization = "secret-authorization"
    failure = HarborAPIError(status_code=500, body={"detail": authorization})
    if operation == "list":
        sdk.secrets.list.side_effect = failure
        call = list_hosted_secrets()
    else:
        sdk.secrets.revoke.side_effect = failure
        call = delete_hosted_secret("PRIVATE_TOKEN", org_id="owner")
    with pytest.raises(RuntimeError) as error:
        await call
    assert error.value.__suppress_context__
    assert authorization not in "".join(traceback.format_exception(error.value))


@pytest.mark.asyncio
@pytest.mark.parametrize("affected", [True, False])
async def test_native_secret_delete_rejects_boolean_affected_counts(sdk, affected):
    from types import SimpleNamespace

    sdk.secrets.revoke.return_value = SimpleNamespace(affected=affected)
    with pytest.raises(RuntimeError, match="affected must be an integer"):
        await delete_hosted_secret("PRIVATE_TOKEN", org_id="owner")
