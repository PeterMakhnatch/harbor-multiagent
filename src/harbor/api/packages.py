"""Optional package lookups used by existing CLI resolution workflows."""

import re

from harbor_client import AsyncHarborAPIClient
from harbor_client.errors import ApiError
from harbor_client.types.dataset_version_manifest import DatasetVersionManifest
from harbor_client.types.task_version_detail import TaskVersionDetail


def _validate_lookup(organization: str, name: str, ref: str) -> None:
    for field, value in (
        ("organization", organization),
        ("name", name),
        ("ref", ref),
    ):
        if isinstance(value, str):
            component = value.removeprefix("sha256:") if field == "ref" else value
            if component not in {".", ".."} and re.fullmatch(
                r"[a-zA-Z0-9._~-]+", component
            ):
                continue
        raise ValueError(f"{field} must be a nonblank, safe path component")


async def task_version(
    client: AsyncHarborAPIClient, *, organization: str, name: str, ref: str
) -> TaskVersionDetail | None:
    _validate_lookup(organization, name, ref)
    try:
        version = await client.packages.get_version(
            organization_name=organization, name=name, ref=ref
        )
    except ApiError as exc:
        if exc.status_code == 404:
            return None
        raise
    if not isinstance(version, TaskVersionDetail):
        raise ValueError(f"Package {organization}/{name} is not a task")
    return version


async def dataset_manifest(
    client: AsyncHarborAPIClient, *, organization: str, name: str, ref: str
) -> DatasetVersionManifest | None:
    _validate_lookup(organization, name, ref)
    try:
        version = await client.packages.get_version_manifest(
            organization_name=organization, name=name, ref=ref
        )
    except ApiError as exc:
        if exc.status_code == 404:
            return None
        raise
    if not isinstance(version, DatasetVersionManifest):
        raise ValueError(f"Package {organization}/{name} is not a dataset")
    return version
