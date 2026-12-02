from unittest.mock import AsyncMock, MagicMock

import pytest

from harbor.api.packages import dataset_manifest, task_version
from harbor_client.errors import ApiError
from harbor_client.types.dataset_version_manifest import DatasetVersionManifest
from harbor_client.types.task_version_detail import TaskVersionDetail

pytestmark = [pytest.mark.unit, pytest.mark.asyncio]


@pytest.fixture(params=["task", "dataset"])
def lookup_case(request):
    client = MagicMock()
    client.packages.get_version = AsyncMock()
    client.packages.get_version_manifest = AsyncMock()
    if request.param == "task":
        return (
            task_version,
            client,
            client.packages.get_version,
            TaskVersionDetail.model_construct(),
        )
    return (
        dataset_manifest,
        client,
        client.packages.get_version_manifest,
        DatasetVersionManifest.model_construct(),
    )


@pytest.mark.parametrize(
    "field,value",
    [
        ("organization", ""),
        ("organization", "org "),
        ("organization", "."),
        ("organization", "a/b"),
        ("organization", "%2e%2e"),
        ("organization", "a?b"),
        ("name", None),
        ("name", "two words"),
        ("name", "x\x00y"),
        ("name", "x\u200by"),
        ("name", "..\\other"),
        ("name", "x%252fy"),
        ("name", "x#y"),
        ("ref", " \t"),
        ("ref", "latest\n"),
        ("ref", "a\x7fb"),
        ("ref", ".."),
        ("ref", "../other"),
        ("ref", "sha256:"),
        ("ref", "sha256:../other"),
    ],
)
async def test_rejects_unsafe_components_before_sdk(lookup_case, field, value):
    lookup, client, _, _ = lookup_case
    args = {"organization": "org", "name": "package", "ref": "latest"}
    args[field] = value

    with pytest.raises(ValueError, match=rf"\b{field}\b"):
        await lookup(client, **args)

    client.packages.get_version.assert_not_called()
    client.packages.get_version_manifest.assert_not_called()


@pytest.mark.parametrize("ref", ["latest", "release-1.2.0", "12", "sha256:abc123"])
async def test_valid_components_preserved(lookup_case, ref):
    lookup, client, sdk_method, expected = lookup_case
    sdk_method.return_value = expected

    version = await lookup(client, organization="My-org_1", name="package.v2", ref=ref)

    assert version is expected
    sdk_method.assert_awaited_once_with(
        organization_name="My-org_1", name="package.v2", ref=ref
    )


async def test_not_found_returns_none(lookup_case):
    lookup, client, sdk_method, _ = lookup_case
    sdk_method.side_effect = ApiError(status_code=404)

    assert (
        await lookup(client, organization="org", name="package", ref="latest") is None
    )
    sdk_method.assert_awaited_once()


async def test_other_api_errors_propagate(lookup_case):
    lookup, client, sdk_method, _ = lookup_case
    error = ApiError(status_code=503)
    sdk_method.side_effect = error

    with pytest.raises(ApiError) as raised:
        await lookup(client, organization="org", name="package", ref="latest")

    assert raised.value is error


async def test_wrong_package_type_rejected(lookup_case):
    lookup, client, sdk_method, _ = lookup_case
    sdk_method.return_value = (
        DatasetVersionManifest.model_construct()
        if lookup is task_version
        else TaskVersionDetail.model_construct()
    )

    with pytest.raises(
        ValueError, match=r"Package org/package is not a (task|dataset)"
    ):
        await lookup(client, organization="org", name="package", ref="latest")
