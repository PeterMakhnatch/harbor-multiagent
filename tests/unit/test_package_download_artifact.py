from pathlib import Path
from typing import Literal
from unittest.mock import AsyncMock, MagicMock

import pytest

from harbor.storage.package_downloads import download_package_artifact

pytestmark = pytest.mark.unit


@pytest.mark.parametrize(
    ("kind", "path", "role", "dataset_version_id"),
    [
        ("task", None, "archive", "dataset-version-id"),
        ("dataset", None, "archive", None),
        ("task", "data/input.txt", "file", None),
        ("dataset", r"data\nested/input.txt", "file", None),
    ],
)
@pytest.mark.asyncio
async def test_download_package_artifact_forwards_valid_arguments(
    tmp_path: Path,
    kind: Literal["task", "dataset"],
    path: str | None,
    role: str,
    dataset_version_id: str | None,
) -> None:
    client = MagicMock()
    client.transfers.download = AsyncMock()
    destination = tmp_path / "artifact"
    destination.write_bytes(b"cached")

    await download_package_artifact(
        client,
        kind,
        " resource-id ",
        destination,
        transfer_id=" transfer-id ",
        path=path,
        dataset_version_id=dataset_version_id,
    )

    client.transfers.download.assert_awaited_once_with(
        kind=kind,
        resource_id=" resource-id ",
        role=role,
        path=path,
        destination=destination,
        transfer_id=" transfer-id ",
        dataset_version_id=dataset_version_id,
    )


@pytest.mark.parametrize(
    ("field", "value"),
    [
        (field, value)
        for field in ("resource_id", "transfer_id", "dataset_version_id")
        for value in ("", "   ", "a\x00b", "a\nb", "a\x7fb", "a\x85b", 123, b"id")
    ]
    + [("resource_id", None), ("transfer_id", None)],
)
@pytest.mark.asyncio
async def test_download_package_artifact_rejects_invalid_identifier(
    tmp_path: Path, field: str, value: object
) -> None:
    client = MagicMock()
    client.transfers.download = AsyncMock()
    args: dict[str, object] = {
        "resource_id": "resource-id",
        "transfer_id": "transfer-id",
    }
    args[field] = value

    with pytest.raises(ValueError, match=field):
        await download_package_artifact(
            client, "task", destination=tmp_path / "artifact", **args
        )

    client.transfers.download.assert_not_called()


@pytest.mark.parametrize("kind", ["", "trial", "Dataset"])
@pytest.mark.asyncio
async def test_download_package_artifact_rejects_invalid_kind(
    tmp_path: Path, kind: str
) -> None:
    client = MagicMock()
    client.transfers.download = AsyncMock()

    with pytest.raises(ValueError, match="kind"):
        await download_package_artifact(
            client,
            kind,
            "resource-id",
            tmp_path / "artifact",
            transfer_id="transfer-id",
        )

    client.transfers.download.assert_not_called()


@pytest.mark.parametrize(
    "path",
    [
        123,
        b"path",
        "",
        "a\x00b",
        "a\tb",
        "a\x7fb",
        "a\x85b",
        "/absolute.txt",
        r"\absolute.txt",
        r"C:\absolute.txt",
        "C:/absolute.txt",
        "C:relative.txt",
        "C:",
        r"\\server\share\absolute.txt",
        "//server/share/absolute.txt",
        "..",
        "../outside.txt",
        r"..\outside.txt",
        "nested/../outside.txt",
        r"nested\../outside.txt",
        r"nested/..\outside.txt",
    ],
)
@pytest.mark.asyncio
async def test_download_package_artifact_rejects_invalid_path(
    tmp_path: Path, path: object
) -> None:
    client = MagicMock()
    client.transfers.download = AsyncMock()

    with pytest.raises(ValueError, match="path"):
        await download_package_artifact(
            client,
            "dataset",
            "resource-id",
            tmp_path / "artifact",
            transfer_id="transfer-id",
            path=path,
        )

    client.transfers.download.assert_not_called()


@pytest.mark.parametrize("target_kind", ["missing", "file", "directory"])
@pytest.mark.asyncio
async def test_download_package_artifact_rejects_destination_symlink(
    tmp_path: Path, target_kind: str
) -> None:
    client = MagicMock()
    client.transfers.download = AsyncMock()
    target = tmp_path / "target"
    if target_kind == "file":
        target.write_bytes(b"cached")
    elif target_kind == "directory":
        target.mkdir()
    destination = tmp_path / "artifact"
    destination.symlink_to(target, target_is_directory=target_kind == "directory")

    with pytest.raises(ValueError, match="destination.*symlink"):
        await download_package_artifact(
            client, "task", "resource-id", destination, transfer_id="transfer-id"
        )

    client.transfers.download.assert_not_called()


@pytest.mark.asyncio
async def test_download_package_artifact_rejects_existing_directory(
    tmp_path: Path,
) -> None:
    client = MagicMock()
    client.transfers.download = AsyncMock()

    with pytest.raises(ValueError, match="destination.*directory"):
        await download_package_artifact(
            client, "task", "resource-id", tmp_path, transfer_id="transfer-id"
        )

    client.transfers.download.assert_not_called()
