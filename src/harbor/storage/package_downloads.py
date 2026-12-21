"""Download negotiated package artifacts through the generated SDK."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path, PureWindowsPath
from typing import Literal
from unicodedata import category

from harbor_client import AsyncHarborAPIClient

from harbor.api.client import create_client


@asynccontextmanager
async def package_download_session() -> AsyncIterator[AsyncHarborAPIClient]:
    """Keep the API client alive for the files in one download batch."""
    async with create_client() as client:
        yield client


def _contains_control_characters(value: str) -> bool:
    return any(category(character) == "Cc" for character in value)


def _validate_identifier(value: object, field: str) -> None:
    if not isinstance(value, str):
        raise ValueError(f"{field} must be a string")
    if not value.strip() or _contains_control_characters(value):
        raise ValueError(f"{field} must be nonblank and contain no control characters")


def _validate_path(path: object) -> None:
    if not isinstance(path, str):
        raise ValueError("path must be a string")
    if not path or _contains_control_characters(path):
        raise ValueError("path must be nonempty and contain no control characters")
    windows_path = PureWindowsPath(path)
    if windows_path.anchor or ".." in windows_path.parts:
        raise ValueError(
            "path must be relative with no drive prefix or '..' components"
        )


async def download_package_artifact(
    client: AsyncHarborAPIClient,
    kind: Literal["task", "dataset"],
    resource_id: str,
    destination: Path,
    *,
    transfer_id: str,
    path: str | None = None,
    dataset_version_id: str | None = None,
) -> None:
    if kind not in ("task", "dataset"):
        raise ValueError("kind must be 'task' or 'dataset'")
    _validate_identifier(resource_id, "resource_id")
    _validate_identifier(transfer_id, "transfer_id")
    if dataset_version_id is not None:
        _validate_identifier(dataset_version_id, "dataset_version_id")
    if path is not None:
        _validate_path(path)
    if destination.is_symlink():
        raise ValueError("destination must not be a symlink")
    if destination.is_dir():
        raise ValueError("destination must not be a directory")

    await client.transfers.download(
        kind=kind,
        resource_id=resource_id,
        role="file" if path is not None else "archive",
        path=path,
        destination=destination,
        transfer_id=transfer_id,
        dataset_version_id=dataset_version_id,
    )
