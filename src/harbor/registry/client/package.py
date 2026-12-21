from __future__ import annotations

from harbor.api.packages import dataset_manifest

from functools import cached_property
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import override
from uuid import uuid4

from harbor_client import AsyncHarborAPIClient
from harbor_client.types import AvailableDatasetTaskDependency

from harbor.models.package.version_ref import (
    format_content_hash,
    normalize_content_hash,
)
from harbor.models.package.reference import PackageReference
from harbor.models.registry import DatasetFileInfo, DatasetMetadata, DatasetSummary
from harbor.models.task.id import GitTaskId, LocalTaskId, PackageTaskId
from harbor.registry.client.base import (
    BaseRegistryClient,
    UnavailableDatasetTasksError,
)
from harbor.utils.logger import logger


def _is_safe_segment(segment: str) -> bool:
    return (
        bool(segment)
        and segment not in (".", "..")
        and not any(char in segment for char in ("/", "\\", "\0"))
        and not PureWindowsPath(segment).drive
    )


def _resolve_cache_root(path: Path) -> Path:
    if path.is_symlink():
        raise ValueError(f"Symlink in dataset cache: {path}")
    return path.resolve()


def _validate_destination(root: Path, resolved_root: Path, destination: Path) -> Path:
    current = root
    for part in destination.relative_to(root).parts:
        current /= part
        if current.is_symlink():
            raise ValueError(f"Symlink in dataset cache: {current}")
    resolved = destination.resolve()
    if resolved == resolved_root or not resolved.is_relative_to(resolved_root):
        raise ValueError(f"Dataset path outside cache: {destination}")
    return resolved


class PackageDatasetClient(BaseRegistryClient):
    @cached_property
    def _api(self) -> AsyncHarborAPIClient:
        from harbor.api.client import create_client

        return create_client()

    @override
    async def _get_dataset_metadata(self, name: str) -> DatasetMetadata:
        ref = PackageReference.parse(name)
        dataset_version = await dataset_manifest(
            self._api,
            organization=ref.org,
            name=ref.short_name,
            ref=ref.ref or "latest",
        )
        if dataset_version is None:
            raise ValueError(f"Dataset version not found: {ref}")
        if dataset_version.yanked_at:
            reason = dataset_version.yanked_reason
            suffix = f": {reason}" if reason else ""
            logger.warning("Dataset version %s is yanked%s", ref, suffix)

        tasks = [
            task
            for task in dataset_version.tasks
            if isinstance(task, AvailableDatasetTaskDependency)
        ]
        missing_task_count = len(dataset_version.tasks) - len(tasks)
        if missing_task_count:
            raise UnavailableDatasetTasksError(str(ref), missing_task_count)

        task_ids: list[GitTaskId | LocalTaskId | PackageTaskId] = []
        for task in tasks:
            if task.organization_name is None or task.task_name is None:
                raise ValueError("An available dataset task has no package name")
            task_ids.append(
                PackageTaskId(
                    org=task.organization_name,
                    name=task.task_name,
                    ref=format_content_hash(task.content_hash),
                )
            )

        # Get dataset-level files (e.g., metric.py)
        files_data = dataset_version.files
        files = [
            DatasetFileInfo(
                path=row.path,
                storage_path=row.storage_path,
                content_hash=row.content_hash,
            )
            for row in files_data
        ]

        return DatasetMetadata(
            name=ref.name,
            version=format_content_hash(dataset_version.content_hash),
            description=dataset_version.description or "",
            task_ids=task_ids,
            metrics=[],
            files=files,
            dataset_version_id=dataset_version.id,
            dataset_version_content_hash=normalize_content_hash(
                dataset_version.content_hash
            ),
        )

    @override
    async def download_dataset_files(
        self,
        metadata: DatasetMetadata,
        overwrite: bool = False,
        output_dir: Path | None = None,
        *,
        transfer_id: str | None = None,
    ) -> dict[str, Path]:
        """Download dataset-level files. Returns {filename: local_path}."""
        from harbor.constants import DATASET_CACHE_DIR
        from harbor.storage.package_downloads import (
            download_package_artifact,
            package_download_session,
        )

        version = metadata.dataset_version_content_hash
        if (
            not metadata.files
            or version is None
            or (output_dir is not None and not version)
        ):
            return {}
        if not metadata.dataset_version_id:
            raise ValueError("Dataset files require a dataset version ID")

        if output_dir is not None:
            cache_dir = output_dir
            resolved_cache = _resolve_cache_root(cache_dir)
        else:
            parts = metadata.name.split("/")
            if len(parts) != 2 or not all(_is_safe_segment(part) for part in parts):
                raise ValueError(f"Invalid dataset name: {metadata.name!r}")
            org, name = parts
            if not _is_safe_segment(version):
                raise ValueError(f"Invalid dataset version: {version!r}")
            cache_dir = DATASET_CACHE_DIR / org / name / version
            resolved_cache = _validate_destination(
                DATASET_CACHE_DIR, _resolve_cache_root(DATASET_CACHE_DIR), cache_dir
            )

        result: dict[str, Path] = {}
        destinations: set[Path] = set()
        for file_info in metadata.files:
            path = file_info.path
            if (
                not path
                or path.startswith("/")
                or any(part and not _is_safe_segment(part) for part in path.split("/"))
            ):
                raise ValueError(f"Invalid dataset file path: {path!r}")
            local_path = cache_dir / PurePosixPath(path)
            resolved_path = _validate_destination(cache_dir, resolved_cache, local_path)
            if resolved_path in destinations:
                raise ValueError(f"Duplicate dataset file path: {path!r}")
            destinations.add(resolved_path)
            result[path] = local_path

        transfer_id = transfer_id or str(uuid4())
        async with package_download_session() as client:
            for path, local_path in result.items():
                if not local_path.exists() or overwrite:
                    await download_package_artifact(
                        client,
                        "dataset",
                        metadata.dataset_version_id,
                        local_path,
                        transfer_id=transfer_id,
                        path=path,
                    )

        return result

    @override
    async def list_datasets(self) -> list[DatasetSummary]:
        """List all visible versions, including untagged and yanked releases."""
        return [
            DatasetSummary(
                name=f"{row.organization_name}/{row.name}",
                version=format_content_hash(row.content_hash),
                description=row.description or "",
                task_count=row.task_count or 0,
            )
            async for row in self._api.packages.list_version_catalog(type="dataset")
        ]
