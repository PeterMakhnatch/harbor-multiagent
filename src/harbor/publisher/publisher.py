from harbor.api.packages import task_version
import asyncio
import errno
import os
import stat
import hashlib
import gzip
import ssl
import tarfile
import tempfile
import time
from collections.abc import Callable, Iterator
from contextlib import ExitStack, contextmanager, nullcontext
from pathlib import Path
from typing import Any, BinaryIO
from uuid import UUID, uuid4

import httpx
from pydantic import BaseModel
from tenacity import (
    retry,
    retry_if_exception,
    stop_after_attempt,
    wait_exponential,
)

from harbor.api.client import create_client
from harbor.constants import ARCHIVE_FILENAME
from harbor.models.dataset.manifest import DatasetManifest
from harbor.models.dataset.paths import DatasetPaths
from harbor.models.package.version_ref import format_content_hash
from harbor.models.task.config import (
    MultiStepRewardStrategy,
    StepConfig,
    TaskConfig,
)
from harbor.models.task.file_filter import TaskFileFilter
from harbor.models.task.paths import TaskPaths
from harbor.models.task.task import Task
from harbor.publisher.packager import Packager
from harbor.storage.api import upload_request_id
from harbor_client.transfers import UploadFile
from harbor_client.errors import ApiConnectionError, ApiTimeoutError
from harbor_client.types.dataset_publish_task_reference import (
    DatasetPublishTaskReference,
)
from harbor_client.types.storage_publication_file import StoragePublicationFile
from harbor_client.types.task_publish_step import TaskPublishStep
from harbor_client.types.storage_task_upload_result import StorageTaskUploadResult
from harbor_client.types.storage_dataset_upload_result import StorageDatasetUploadResult

PACKAGE_DIR = "packages"
MAX_METADATA_TEXT_BYTES = 16 * 1024 * 1024
_NON_RETRYABLE_LOCAL_OS_ERRORS = (
    FileNotFoundError,
    IsADirectoryError,
    NotADirectoryError,
    PermissionError,
)


def _is_retryable_publish_error(exc: BaseException) -> bool:
    if isinstance(exc, _NON_RETRYABLE_LOCAL_OS_ERRORS):
        return False
    return isinstance(
        exc,
        (
            httpx.RequestError,
            ApiConnectionError,
            ApiTimeoutError,
            ssl.SSLError,
            OSError,
        ),
    )


@contextmanager
def _resolve_contained_regular_file(
    root: Path, relative: str | Path, *, allow_contained_symlinks: bool = False
) -> Iterator[BinaryIO]:
    relative = Path(relative)
    if relative.anchor or not relative.parts or ".." in relative.parts:
        raise ValueError(f"File must stay within {root}: {relative}")
    flags = os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_NOFOLLOW", 0)
    with ExitStack() as stack:
        dir_fd = None
        before: os.stat_result | None = None
        try:
            if os.open in os.supports_dir_fd:
                dir_fd = os.open(root, flags | os.O_DIRECTORY)
                stack.callback(os.close, dir_fd)
                for part in relative.parts[:-1]:
                    dir_fd = os.open(part, flags | os.O_DIRECTORY, dir_fd=dir_fd)
                    stack.callback(os.close, dir_fd)
                source = relative.name
            else:
                source = (root / relative).absolute()
                if source.parent.resolve() != source.parent:
                    raise ValueError(f"File must stay within {root}: {relative}")
            before = os.stat(source, dir_fd=dir_fd, follow_symlinks=False)
            if stat.S_ISLNK(before.st_mode) and allow_contained_symlinks:
                resolved_root = root.resolve(strict=True)
                resolved = (root / relative).resolve(strict=True)
                if not resolved.is_relative_to(resolved_root):
                    raise ValueError(f"File must stay within {root}: {relative}")
                before = os.stat(resolved, follow_symlinks=False)
                if not stat.S_ISREG(before.st_mode):
                    raise ValueError(f"Expected a regular file: {root / relative}")
                fd = os.open(resolved, flags | getattr(os, "O_BINARY", 0))
            else:
                if not stat.S_ISREG(before.st_mode):
                    raise ValueError(f"Expected a regular file: {root / relative}")
                fd = os.open(source, flags | getattr(os, "O_BINARY", 0), dir_fd=dir_fd)
        except OSError as exc:
            if exc.errno in (errno.ELOOP, errno.ENOTDIR) or (
                exc.errno == errno.ENOENT
                and before is not None
                and stat.S_ISLNK(before.st_mode)
            ):
                raise ValueError(f"Unsafe file path: {root / relative}") from exc
            raise
        stack.callback(os.close, fd)
        opened = os.fstat(fd)
        if not stat.S_ISREG(opened.st_mode) or not os.path.samestat(before, opened):
            raise ValueError(f"Expected a regular file: {root / relative}")
        with os.fdopen(fd, "rb", closefd=False) as handle:
            yield handle


def _hash_regular_file(
    path: Path,
    *,
    root: Path | None = None,
    copy_to: Path | None = None,
    allow_contained_symlinks: bool = False,
) -> tuple[str, int]:
    digest = hashlib.sha256()
    size = 0
    relative = path.name if root is None else path
    with (
        _resolve_contained_regular_file(
            root or path.parent,
            relative,
            allow_contained_symlinks=allow_contained_symlinks,
        ) as handle,
        copy_to.open("xb") if copy_to is not None else nullcontext() as output,
    ):
        while chunk := handle.read(64 * 1024):
            digest.update(chunk)
            size += len(chunk)
            if output is not None:
                output.write(chunk)
    return digest.hexdigest(), size


def _read_bounded_regular_text(path: Path, *, root: Path | None = None) -> str:
    root = path.parent if root is None else root
    with _resolve_contained_regular_file(root, path.relative_to(root)) as handle:
        data = handle.read(MAX_METADATA_TEXT_BYTES + 1)
    if len(data) > MAX_METADATA_TEXT_BYTES:
        raise ValueError(f"Metadata exceeds {MAX_METADATA_TEXT_BYTES} bytes: {path}")
    return data.decode("utf-8").replace("\r\n", "\n").replace("\r", "\n")


def _read_optional_text(path: Path) -> str | None:
    try:
        return _read_bounded_regular_text(path)
    except FileNotFoundError:
        return None


def _clean_text(value: str) -> str:
    """Remove NUL characters from text fields before publishing them."""
    return value.replace("\x00", "")


def _build_step_payload(
    paths: TaskPaths, steps: list[StepConfig]
) -> list[TaskPublishStep]:
    rows: list[TaskPublishStep] = []
    for i, step in enumerate(steps):
        instruction_path = paths.step_instruction_path(step.name)
        rows.append(
            TaskPublishStep(
                step_index=i,
                name=step.name,
                instruction=_clean_text(
                    _read_bounded_regular_text(instruction_path, root=paths.task_dir)
                ),
                agent_config=step.agent.model_dump(mode="json"),
                verifier_config=step.verifier.model_dump(mode="json"),
                healthcheck_config=(
                    step.healthcheck.model_dump(mode="json")
                    if step.healthcheck
                    else None
                ),
                min_reward=step.min_reward,
            )
        )
    return rows


class PublicationOutcomeUnknownError(RuntimeError):
    """The publication request lost its response and must not be replayed."""


class PublishResult(BaseModel):
    name: str
    content_hash: str
    archive_path: str
    file_count: int
    archive_size_bytes: int
    build_time_sec: float
    upload_time_sec: float
    rpc_time_sec: float = 0.0
    skipped: bool = False
    revision: int | None = None
    tags: list[str] | None = None
    db_skipped: bool = False


class BatchPublishResult(BaseModel):
    results: list[PublishResult]
    total_time_sec: float


class DatasetPublishResult(BaseModel):
    name: str
    content_hash: str
    revision: int
    task_count: int
    file_count: int
    skipped: bool = False
    db_skipped: bool = False
    rpc_time_sec: float = 0.0
    tags: list[str] | None = None


class Publisher:
    def __init__(self) -> None:
        self._api = create_client(require_auth=True)

    @staticmethod
    def _create_archive(task_dir: Path, files: list[Path], dest: Path) -> None:
        with (
            dest.open("wb") as output,
            gzip.GzipFile(
                filename="", mode="wb", fileobj=output, mtime=0
            ) as compressed,
            tarfile.open(fileobj=compressed, mode="w") as tar,
        ):
            for f in files:
                rel = f.relative_to(task_dir).as_posix()
                info = tarfile.TarInfo(name=rel)
                with _resolve_contained_regular_file(
                    task_dir, rel, allow_contained_symlinks=True
                ) as handle:
                    source_stat = os.fstat(handle.fileno())
                    info.size = source_stat.st_size
                    info.mode = 0o755 if source_stat.st_mode & 0o111 else 0o644
                    tar.addfile(info, handle)

    @retry(
        retry=retry_if_exception(_is_retryable_publish_error),
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=1, min=1, max=8),
        reraise=True,
    )
    async def publish_task(
        self,
        task_dir: Path,
        tags: set[str] | None = None,
        visibility: str = "public",
        *,
        temporary_key: UUID | None = None,
        organization: str | None = None,
    ) -> PublishResult:
        """Publish normally, or reserve a private destination with a stable key."""
        task_dir = task_dir.resolve()
        paths = TaskPaths(task_dir)
        config = TaskConfig.model_validate_toml(
            _read_bounded_regular_text(paths.config_path)
        )
        if config.task is None and temporary_key is None:
            raise ValueError("task.toml must contain a [task] section with a name")

        if not config.environment.docker_image and not paths.environment_dir.is_dir():
            raise ValueError(f"Task directory {task_dir} is missing environment/.")

        try:
            instruction = _read_optional_text(paths.instruction_path)
            if instruction is None and not config.steps:
                instruction = ""
            readme = _read_optional_text(paths.readme_path) or ""
            file_filter = TaskFileFilter(task_dir)
            Task._validate_input_paths(config, paths, file_filter=file_filter)
            Task._validate_tests(config, paths, file_filter=file_filter)
            steps = _build_step_payload(paths, config.steps or [])
            _read_optional_text(paths.gitignore_path)
        except FileNotFoundError as e:
            raise ValueError(str(e)) from e

        build_start = time.monotonic()
        files = Packager.collect_files(task_dir)
        outer = hashlib.sha256()
        file_rows: list[StoragePublicationFile] = []
        for f in files:
            rel = f.relative_to(task_dir).as_posix()
            fhash, size = _hash_regular_file(
                Path(rel), root=task_dir, allow_contained_symlinks=True
            )
            outer.update(f"{rel}\0{fhash}\n".encode())
            file_rows.append(
                StoragePublicationFile(path=rel, content_hash=fhash, size_bytes=size)
            )
        content_hash = outer.hexdigest()
        temporary_package_id: str | None = None
        if temporary_key is not None:
            organization_id = (
                (await self._api.organizations.get_by_name(name=organization)).id
                if organization is not None
                else None
            )
            reservation = await self._api.packages.reserve_temporary_task(
                content_hash=content_hash,
                idempotency_key=str(temporary_key),
                organization_id=organization_id,
                name=(
                    config.task.short_name if config.task else task_dir.resolve().name
                ),
            )
            temporary_package_id = reservation.package_id
            destination_org = reservation.organization_name
            destination_name = reservation.name
        else:
            if config.task is None:
                raise ValueError("task.toml must contain a [task] section with a name")
            destination_org = config.task.org
            destination_name = config.task.short_name
            await self._api.organizations.ensure(organization_name=destination_org)
        destination = f"{destination_org}/{destination_name}"
        applied_tags = (
            set() if temporary_key is not None else {"latest"} | (tags or set())
        )

        # Preflight: skip archive creation and upload if version already exists
        existing_version = await task_version(
            self._api,
            organization=destination_org,
            name=destination_name,
            ref=format_content_hash(content_hash),
        )
        if existing_version is not None:
            build_time = time.monotonic() - build_start
            return PublishResult(
                name=destination,
                content_hash=content_hash,
                archive_path=existing_version.archive_path,
                file_count=len(files),
                archive_size_bytes=0,
                build_time_sec=round(build_time, 3),
                upload_time_sec=0.0,
                rpc_time_sec=0.0,
                skipped=True,
                revision=None,
                tags=sorted(applied_tags),
                db_skipped=True,
            )

        build_time = time.monotonic() - build_start
        upload_time = 0.0
        skipped = False

        # Register the uploaded task version through the API.

        registration_start = time.monotonic()
        try:
            metadata = dict(
                tags=sorted(applied_tags),
                description=_clean_text(config.task.description) if config.task else "",
                authors=[a.model_dump(mode="json") for a in config.task.authors]
                if config.task
                else [],
                keywords=config.task.keywords if config.task else [],
                metadata=config.metadata,
                verifier_config=config.verifier.model_dump(mode="json"),
                agent_config=config.agent.model_dump(mode="json"),
                environment_config=config.environment.model_dump(mode="json"),
                instruction=_clean_text(instruction)
                if instruction is not None
                else None,
                readme=_clean_text(readme),
                files=[
                    row.model_dump(mode="json", exclude_none=True) for row in file_rows
                ],
                visibility="private" if temporary_key is not None else visibility,
                multi_step_reward_strategy=(
                    (
                        config.multi_step_reward_strategy
                        or MultiStepRewardStrategy.MEAN
                    ).value
                    if config.steps
                    else None
                ),
                healthcheck_config=(
                    config.environment.healthcheck.model_dump(mode="json")
                    if config.environment.healthcheck
                    else None
                ),
                steps=[row.model_dump(mode="json") for row in steps] if steps else None,
                config=config.model_dump(mode="json"),
            )
            owner_organization = await self._api.organizations.ensure(
                organization_name=destination_org
            )
            with tempfile.TemporaryDirectory() as tmp:
                local_archive = Path(tmp) / ARCHIVE_FILENAME
                self._create_archive(task_dir, files, local_archive)
                archive_size = local_archive.stat().st_size
                upload_start = time.monotonic()
                receipt = await self._api.transfers.upload(
                    kind="task",
                    request_id=upload_request_id(
                        "task",
                        destination,
                        metadata,
                        [(ARCHIVE_FILENAME, local_archive)],
                    ),
                    organization_id=owner_organization.organization_id,
                    name=destination_name,
                    content_hash=content_hash,
                    metadata=metadata,
                    files=[UploadFile(ARCHIVE_FILENAME, local_archive, "archive")],
                    **(
                        {"resource_id": temporary_package_id}
                        if temporary_package_id is not None
                        else {}
                    ),
                )
                upload_time = time.monotonic() - upload_start
            if not isinstance(receipt.result, StorageTaskUploadResult):
                raise RuntimeError("The API did not confirm task publication")
            registration = receipt.result
            published = await task_version(
                self._api,
                organization=destination_org,
                name=destination_name,
                ref=format_content_hash(content_hash),
            )
            if published is None:
                raise RuntimeError("Published package is not a task")
            remote_path = published.archive_path

        except (httpx.RequestError, ApiConnectionError, ApiTimeoutError) as exc:
            # Retrying the outer workflow could replay an already committed write.
            raise PublicationOutcomeUnknownError(
                f"Publication outcome is unknown for {destination}@sha256:{content_hash}. "
                "The API response was lost. Inspect this version before publishing again."
            ) from exc

        rpc_time = time.monotonic() - registration_start
        created = registration.created
        revision = registration.revision if created else None

        return PublishResult(
            name=destination,
            content_hash=content_hash,
            archive_path=remote_path,
            file_count=len(files),
            archive_size_bytes=archive_size,
            build_time_sec=round(build_time, 3),
            upload_time_sec=round(upload_time, 3),
            rpc_time_sec=round(rpc_time, 3),
            skipped=skipped,
            revision=revision,
            tags=sorted(applied_tags),
            db_skipped=not created,
        )

    async def publish_tasks(
        self,
        task_dirs: list[Path],
        *,
        max_concurrency: int = 100,
        tags: set[str] | None = None,
        visibility: str = "public",
        temporary: bool = False,
        organization: str | None = None,
        on_task_upload_start: Callable[[Path], Any] | None = None,
        on_task_upload_complete: Callable[[Path, PublishResult], Any] | None = None,
    ) -> BatchPublishResult:
        """Publish a batch with bounded concurrency and input-ordered results.

        Temporary mode uses private, untagged destinations in ``organization``
        (or the caller's personal organization), with the same progress/error
        handling as ordinary publishing. Release visibility and tags apply only
        to ordinary publishing.
        """
        if (
            isinstance(max_concurrency, bool)
            or not isinstance(max_concurrency, int)
            or max_concurrency < 1
        ):
            raise ValueError("max_concurrency must be an integer >= 1")
        if not task_dirs:
            return BatchPublishResult(results=[], total_time_sec=0.0)

        start = time.monotonic()
        results: list[PublishResult | None] = [None] * len(task_dirs)
        semaphore = asyncio.Semaphore(max_concurrency)

        async def _publish(index: int, task_dir: Path) -> None:
            async with semaphore:
                try:
                    if on_task_upload_start:
                        on_task_upload_start(task_dir)
                    result = await self.publish_task(
                        task_dir,
                        tags=tags,
                        visibility=visibility,
                        temporary_key=uuid4() if temporary else None,
                        organization=organization,
                    )
                    results[index] = result
                    if on_task_upload_complete:
                        on_task_upload_complete(task_dir, result)
                except Exception as exc:
                    exc.add_note(f"while publishing task {task_dir}")
                    raise

        async with asyncio.TaskGroup() as tg:
            for i, task_dir in enumerate(task_dirs):
                tg.create_task(_publish(i, task_dir))

        return BatchPublishResult(
            results=[r for r in results if r is not None],
            total_time_sec=round(time.monotonic() - start, 3),
        )

    async def publish_dataset(
        self,
        dataset_dir: Path,
        tags: set[str] | None = None,
        visibility: str = "public",
        promote_tasks: bool = False,
    ) -> DatasetPublishResult:
        with tempfile.TemporaryDirectory() as tmp:
            return await self._publish_dataset(
                dataset_dir, tags, visibility, promote_tasks, Path(tmp)
            )

    async def _publish_dataset(
        self,
        dataset_dir: Path,
        tags: set[str] | None,
        visibility: str,
        promote_tasks: bool,
        staging_dir: Path,
    ) -> DatasetPublishResult:
        paths = DatasetPaths(dataset_dir)
        manifest = DatasetManifest.from_toml(
            _read_bounded_regular_text(paths.manifest_path)
        )
        file_infos: list[StoragePublicationFile] = []
        upload_files: list[UploadFile] = []
        for file_ref in manifest.files:
            staged = staging_dir / str(len(upload_files))
            fhash, size = _hash_regular_file(
                Path(file_ref.path), root=paths.dataset_dir, copy_to=staged
            )
            file_infos.append(
                StoragePublicationFile(
                    path=file_ref.path,
                    content_hash=fhash,
                    size_bytes=size,
                )
            )
            upload_files.append(UploadFile(file_ref.path, staged, "file"))

        readme = _read_optional_text(paths.readme_path)

        applied_tags = {"latest"} | (tags or set())

        task_refs = [
            DatasetPublishTaskReference(
                organization_name=ref.org, name=ref.short_name, digest=ref.digest
            )
            for ref in manifest.tasks
        ]

        registration_start = time.monotonic()
        metadata = dict(
            tags=sorted(applied_tags),
            description=_clean_text(manifest.dataset.description),
            authors=[a.model_dump(mode="json") for a in manifest.dataset.authors],
            tasks=[row.model_dump(mode="json") for row in task_refs],
            files=[
                row.model_dump(mode="json", exclude_none=True) for row in file_infos
            ],
            readme=_clean_text(readme) if readme is not None else None,
            visibility=visibility,
            promote_tasks=promote_tasks,
        )
        organization = await self._api.organizations.ensure(
            organization_name=manifest.dataset.org
        )
        upload = self._api.transfers.upload(
            kind="dataset",
            request_id=upload_request_id(
                "dataset",
                manifest.dataset.name,
                metadata,
                [(file.path, file.source) for file in upload_files],
            ),
            organization_id=organization.organization_id,
            name=manifest.dataset.short_name,
            metadata=metadata,
            files=upload_files,
        )
        try:
            receipt = await upload
        except (httpx.RequestError, ApiConnectionError, ApiTimeoutError) as exc:
            raise PublicationOutcomeUnknownError(
                f"Publication outcome is unknown for {manifest.dataset.name}. "
                "The API response was lost. Inspect this dataset before publishing again."
            ) from exc
        if not isinstance(receipt.result, StorageDatasetUploadResult):
            raise RuntimeError("The API did not confirm dataset publication")
        registration = receipt.result
        rpc_time = time.monotonic() - registration_start

        created = registration.created
        content_hash = registration.content_hash

        return DatasetPublishResult(
            name=manifest.dataset.name,
            content_hash=content_hash,
            revision=registration.revision,
            task_count=manifest.task_count,
            file_count=len(file_infos),
            skipped=not created,
            db_skipped=not created,
            rpc_time_sec=round(rpc_time, 3),
            tags=sorted(applied_tags),
        )
