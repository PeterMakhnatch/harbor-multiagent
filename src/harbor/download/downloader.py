"""Download authorized job and trial archives using API-negotiated transfers.

Archives remain self-contained: the runtime stages and extracts them locally,
then atomically replaces the destination. A missing job archive can be rebuilt
from the visible trial archives returned by the API.
"""

from __future__ import annotations

import asyncio
import errno
import gzip
import json
import logging
import os
import shutil
import stat
import tarfile
import tempfile
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from io import BytesIO
from pathlib import Path
from typing import Any, Literal, override
from uuid import UUID

from pydantic import BaseModel, ValidationError

from harbor.api.client import create_client, require_api_credential
from harbor.models.job.result import JobResult, JobStats
from harbor.models.trial.result import TrialResult
from harbor.utils.path_safety import validated_download_path
from harbor_client.errors import ApiError
from harbor_client.transfers import StorageTransferError
from harbor_client.types.job_detail import JobDetail
from harbor_client.types.trial_detail import TrialDetail
from harbor_client.types.trial_summary import TrialSummary

logger = logging.getLogger(__name__)

TRIAL_DOWNLOAD_CONCURRENCY = 16
RETRY_DOWNLOAD_DIR = "_retries"
MAX_ARCHIVE_COMPRESSED_BYTES = 512 * 1024 * 1024
MAX_ARCHIVE_MEMBERS = 50_000
MAX_ARCHIVE_EXTRACTED_BYTES = 2 * 1024 * 1024 * 1024
MAX_RESULT_JSON_BYTES = 16 * 1024 * 1024
_ARCHIVE_CHUNK_BYTES = 64 * 1024
_MAX_ARCHIVE_METADATA_BYTES = 128 * 1024 * 1024
_MAX_ARCHIVE_METADATA_RECORD_BYTES = 4 * 1024 * 1024


@dataclass
class _DownloadedTrial:
    """A trial whose archive was fetched and parsed during reconstruction."""

    row: TrialDetail
    result: TrialResult
    archive_size_bytes: int


@dataclass
class _MissingTrial:
    """A trial whose archive could not be downloaded or parsed."""

    row: TrialDetail
    reason: str


@dataclass
class _Reconstruction:
    """Summary of a job rebuilt from its trial archives."""

    archive_size_bytes: int
    n_trials_downloaded: int
    n_trials_missing: int
    n_trials_from_job_archive: int = 0


class JobDownloadResult(BaseModel):
    job_id: str
    job_name: str
    # Final on-disk path of the job_dir (i.e. ``<output_dir>/<job_name>``).
    output_dir: Path
    archive_size_bytes: int = 0
    download_time_sec: float = 0.0
    reconstructed_from_trials: bool = False
    manifest_path: Path | None = None
    n_trials_downloaded: int = 0
    n_trials_missing: int = 0
    # Trials missing from the job archive; fetched individually.
    n_trials_added_after_archive: int = 0


class TrialDownloadResult(BaseModel):
    trial_id: str
    trial_name: str
    # Final on-disk path of the trial_dir (i.e. ``<output_dir>/<trial_name>``).
    output_dir: Path
    archive_size_bytes: int = 0
    download_time_sec: float = 0.0


class Downloader:
    def __init__(self) -> None:
        self._api = create_client(require_auth=True)

    async def _download_archive(
        self, kind: Literal["job", "trial"], resource_id: str
    ) -> bytes:
        with tempfile.TemporaryDirectory() as tmp:
            destination = Path(tmp) / "archive.tar.gz"
            await self._api.transfers.download(
                kind=kind,
                resource_id=resource_id,
                role="archive",
                destination=destination,
            )
            return _read_bounded_regular_bytes(
                destination, MAX_ARCHIVE_COMPRESSED_BYTES
            )

    async def download_job(
        self,
        job_id: UUID,
        output_dir: Path,
        *,
        overwrite: bool = False,
        include_retries: bool = False,
    ) -> JobDownloadResult:
        """Download a job archive and extract it under ``output_dir``.

        On success, the job_dir lives at ``output_dir / job_name``. Raises if
        the job is not accessible, has no archive recorded, or the target
        dir already exists and ``overwrite`` is False.
        """
        # Auth check: mirror upload — friendly early failure rather than an
        # opaque 401 from a later call.
        require_api_credential()

        try:
            job = (await self._api.jobs.get(job_id=str(job_id))).job
        except ApiError as exc:
            if exc.status_code != 404:
                raise
            job = None
        if job is None:
            raise RuntimeError(f"Job {job_id} not found or not accessible.")

        job_name = job.name
        target = validated_download_path(output_dir, job_name)
        _check_target_dir(target, overwrite=overwrite)

        t0 = time.monotonic()
        with _staging_dir(output_dir) as staging_parent:
            staged_target = validated_download_path(staging_parent, job_name)

            # Preferred path: the full job archive is present in storage.
            archive_size = await self._extract_job_archive(job, staged_target)
            if archive_size is not None:
                summaries = await self._trials_missing_from_archive(
                    job_id, staged_target, include_retries=include_retries
                )
                if summaries is None:
                    _replace_target_dir(staged_target, target, overwrite=overwrite)
                    return JobDownloadResult(
                        job_id=str(job_id),
                        job_name=job_name,
                        output_dir=target,
                        archive_size_bytes=archive_size,
                        download_time_sec=time.monotonic() - t0,
                        n_trials_downloaded=_count_trial_dirs(target),
                    )
                # Attempts uploaded after the archive: lay the job out with the
                # same rules as reconstruction, reusing the archived trials.
                archive_dir = staged_target.with_name(f"{job_name}.archive")
                staged_target.rename(archive_dir)
                rebuilt = await self._reconstruct_job_from_trials(
                    job_id=job_id,
                    job=job,
                    target=staged_target,
                    include_retries=include_retries,
                    summaries=summaries,
                    archive_dir=archive_dir,
                )
                _replace_target_dir(staged_target, target, overwrite=overwrite)
                return JobDownloadResult(
                    job_id=str(job_id),
                    job_name=job_name,
                    output_dir=target,
                    archive_size_bytes=archive_size + rebuilt.archive_size_bytes,
                    download_time_sec=time.monotonic() - t0,
                    manifest_path=target / "download_manifest.json",
                    n_trials_downloaded=rebuilt.n_trials_downloaded,
                    n_trials_missing=rebuilt.n_trials_missing,
                    n_trials_added_after_archive=(
                        rebuilt.n_trials_downloaded - rebuilt.n_trials_from_job_archive
                    ),
                )

            # Fallback: the job archive is missing — rebuild from trial archives.
            reconstruction = await self._reconstruct_job_from_trials(
                job_id=job_id,
                job=job,
                target=staged_target,
                include_retries=include_retries,
            )
            _replace_target_dir(staged_target, target, overwrite=overwrite)
            return JobDownloadResult(
                job_id=str(job_id),
                job_name=job_name,
                output_dir=target,
                archive_size_bytes=reconstruction.archive_size_bytes,
                download_time_sec=time.monotonic() - t0,
                reconstructed_from_trials=True,
                manifest_path=target / "download_manifest.json",
                n_trials_downloaded=reconstruction.n_trials_downloaded,
                n_trials_missing=reconstruction.n_trials_missing,
            )

    async def _extract_job_archive(
        self, job: JobDetail, staged_target: Path
    ) -> int | None:
        """Fetch and extract the full job archive into ``staged_target``.

        Returns the archive size on success, or ``None`` when there is no
        archive on record or the archive object is gone from storage — in both
        cases the caller should fall back to trial reconstruction.
        """
        try:
            archive_bytes = await self._download_archive("job", str(job.id))
        except Exception as exc:
            if not _is_storage_not_found(exc):
                raise
            logger.debug(
                "Job archive was not found; reconstructing job %s from trials",
                job.id,
            )
            return None

        _extract_tarball(archive_bytes, staged_target.parent)
        if staged_target.is_symlink() or not staged_target.is_dir():
            raise RuntimeError(
                f"Job archive for {job.id} did not contain expected "
                f"directory {staged_target.name!r}."
            )
        return len(archive_bytes)

    async def _trials_missing_from_archive(
        self, job_id: UUID, target: Path, *, include_retries: bool
    ) -> list[TrialSummary] | None:
        """Return the job's trial listing when the archive lacks any of them."""
        archived = _archived_trial_dirs(target)
        summaries = [
            summary
            async for summary in self._api.trials.list(
                job_id=str(job_id),
                attempts="all" if include_retries else "latest",
                sort="name",
            )
        ]
        summary_ids = [_required_trial_id(summary.id) for summary in summaries]
        if all(trial_id in archived for trial_id in summary_ids):
            return None
        return summaries

    async def download_trial(
        self,
        trial_id: UUID,
        output_dir: Path,
        *,
        overwrite: bool = False,
    ) -> TrialDownloadResult:
        """Download a per-trial archive and extract it under ``output_dir``.

        On success, the trial_dir lives at ``output_dir / trial_name``.
        """
        require_api_credential()

        try:
            trial = (await self._api.trials.get(trial_id=str(trial_id))).trial
        except ApiError as exc:
            if exc.status_code != 404:
                raise
            trial = None
        if trial is None:
            raise RuntimeError(f"Trial {trial_id} not found or not accessible.")

        archive_path = trial.artifacts.get("archive")
        if not archive_path:
            raise RuntimeError(
                f"Trial {trial_id} has no archive on record. It was likely "
                "uploaded before trial archiving existed, or the upload was "
                "interrupted."
            )

        trial_name = trial.name
        target = validated_download_path(output_dir, trial_name)
        _check_target_dir(target, overwrite=overwrite)

        t0 = time.monotonic()
        with _staging_dir(output_dir) as staging_parent:
            staged_target = validated_download_path(staging_parent, trial_name)
            staged_target.mkdir(parents=True, exist_ok=True)
            archive_bytes = await self._download_archive("trial", str(trial_id))
            # Per-trial archives are rooted at the trial_dir contents directly
            # (no enclosing directory — see `_create_trial_archive`), so we
            # extract straight into the staged target.
            _extract_tarball(archive_bytes, staged_target)
            _replace_target_dir(staged_target, target, overwrite=overwrite)

        return TrialDownloadResult(
            trial_id=str(trial_id),
            trial_name=trial_name,
            output_dir=target,
            archive_size_bytes=len(archive_bytes),
            download_time_sec=time.monotonic() - t0,
        )

    async def _reconstruct_job_from_trials(
        self,
        *,
        job_id: UUID,
        job: JobDetail,
        target: Path,
        include_retries: bool,
        summaries: list[TrialSummary] | None = None,
        archive_dir: Path | None = None,
    ) -> _Reconstruction:
        """Lay out the job from Hub's trial list, latest attempts first.

        Trials already extracted from the job archive in ``archive_dir`` are
        reused instead of downloaded again, so both download paths share the
        same attempt selection, retry layout, and job ``result.json``.
        """
        if summaries is None:
            summaries = [
                summary
                async for summary in self._api.trials.list(
                    job_id=str(job_id),
                    attempts="all" if include_retries else "latest",
                    sort="name",
                )
            ]
        summary_ids = [_required_trial_id(summary.id) for summary in summaries]
        trials = [
            (await self._api.trials.get(trial_id=trial_id)).trial
            for trial_id in summary_ids
        ]
        trial_ids = {trial.id: _required_trial_id(trial.id) for trial in trials}
        if not trials:
            raise RuntimeError(
                f"Job {job_id} has no job archive and no trial rows to reconstruct."
            )
        if target.is_symlink() or (
            archive_dir is not None and archive_dir.is_symlink()
        ):
            raise RuntimeError("Reconstruction directories must not be symbolic links.")
        archived = _archived_trial_dirs(archive_dir) if archive_dir else {}

        target.mkdir(parents=True, exist_ok=True)
        if archive_dir is not None:
            for entry in archive_dir.iterdir():
                if (
                    not entry.is_symlink()
                    and entry.is_file()
                    and entry.name != "result.json"
                ):
                    destination = validated_download_path(target, entry.name)
                    if destination.exists() or destination.is_symlink():
                        raise RuntimeError(
                            f"Conflicting archive destination: {destination}"
                        )
                    entry.rename(destination)
        config_path = target / "config.json"
        if not (config_path.exists() or config_path.is_symlink()):
            _write_json(config_path, job.config or {})
        log_path = target / "job.log"
        if not (log_path.exists() or log_path.is_symlink()):
            _write_synthetic_job_log(log_path, job_id=job_id, trials=trials)

        download_rows = [
            trial
            for trial in trials
            if trial.artifacts.get("archive") or trial_ids[trial.id] in archived
        ]
        destinations = [_trial_destination(target, trial) for trial in download_rows]
        if len(destinations) != len(set(destinations)):
            raise RuntimeError(
                f"Job {job_id} has conflicting trial download destinations."
            )
        downloaded: list[_DownloadedTrial] = []
        missing_artifacts: list[_MissingTrial] = [
            _MissingTrial(row=trial, reason="no_archive_path")
            for trial in trials
            if not trial.artifacts.get("archive")
            and trial_ids[trial.id] not in archived
        ]
        semaphore = asyncio.Semaphore(TRIAL_DOWNLOAD_CONCURRENCY)
        n_from_job_archive = 0

        async def _download_one(trial: TrialDetail) -> None:
            nonlocal n_from_job_archive
            trial_dir = _trial_destination(target, trial)
            trial_id = trial_ids[trial.id]
            reused = archived.pop(trial_id, None)
            if reused is not None:
                trial_dir.parent.mkdir(parents=True, exist_ok=True)
                reused.rename(trial_dir)
                trial_result, reason = _load_trial_result(trial_dir / "result.json")
                if trial_result is None:
                    missing_artifacts.append(_MissingTrial(row=trial, reason=reason))
                    shutil.rmtree(trial_dir)
                    return
                n_from_job_archive += 1
                downloaded.append(
                    _DownloadedTrial(
                        row=trial, result=trial_result, archive_size_bytes=0
                    )
                )
                return
            async with semaphore:
                try:
                    archive_bytes = await self._download_archive("trial", trial_id)
                except Exception as exc:
                    if _is_storage_not_found(exc):
                        missing_artifacts.append(
                            _MissingTrial(row=trial, reason="archive_object_not_found")
                        )
                        return
                    raise

            trial_dir.mkdir(parents=True, exist_ok=True)
            _extract_tarball(archive_bytes, trial_dir)
            trial_result, reason = _load_trial_result(trial_dir / "result.json")
            if trial_result is None:
                missing_artifacts.append(_MissingTrial(row=trial, reason=reason))
                shutil.rmtree(trial_dir)
                return
            downloaded.append(
                _DownloadedTrial(
                    row=trial,
                    result=trial_result,
                    archive_size_bytes=len(archive_bytes),
                )
            )

        async with asyncio.TaskGroup() as task_group:
            for trial in download_rows:
                task_group.create_task(_download_one(trial))
        if archive_dir is not None:
            _keep_unlisted_archived_trials(archive_dir, target, trials)

        downloaded.sort(key=lambda item: item.row.name)
        n_total_trials = max(
            job.rollouts.n_total - job.n_retries,
            sum(_is_latest_retry(trial) for trial in trials),
        )
        stats = _build_job_stats(
            downloaded=downloaded,
            trials=trials,
            missing_artifacts=missing_artifacts,
            n_total_trials=n_total_trials,
        )

        job_result = JobResult(
            id=job_id,
            started_at=_coerce_datetime(job.started_at),
            updated_at=None,
            finished_at=_coerce_optional_datetime(job.finished_at),
            n_total_trials=n_total_trials,
            stats=stats,
        )
        (target / "result.json").write_text(job_result.model_dump_json(indent=4))

        _write_json(
            target / "download_manifest.json",
            _build_manifest(
                job_id=job_id,
                job=job,
                reconstructed_from_trials=archive_dir is None,
                trials=trials,
                downloaded=downloaded,
                missing_artifacts=missing_artifacts,
                n_total_trials=n_total_trials,
            ),
        )

        return _Reconstruction(
            archive_size_bytes=sum(item.archive_size_bytes for item in downloaded),
            n_trials_downloaded=len(downloaded),
            n_trials_missing=len(missing_artifacts),
            n_trials_from_job_archive=n_from_job_archive,
        )


@contextmanager
def _staging_dir(output_dir: Path) -> Iterator[Path]:
    """Yield a sibling temp dir that downloads extract into, removed on exit.

    Staging next to the final target (rather than the system temp dir) keeps the
    final move atomic — a same-filesystem rename instead of a cross-device copy.
    """
    output_dir.mkdir(parents=True, exist_ok=True)
    staging_parent = Path(tempfile.mkdtemp(prefix=".harbor-download-", dir=output_dir))
    try:
        yield staging_parent
    finally:
        if staging_parent.exists():
            shutil.rmtree(staging_parent)


def _check_target_dir(target: Path, *, overwrite: bool) -> None:
    """Raise if ``target`` already exists and ``overwrite`` is not set."""
    if (target.exists() or target.is_symlink()) and not overwrite:
        raise RuntimeError(f"{target} already exists. Pass --overwrite to replace it.")
    validated_download_path(target.parent, target.name)
    target.parent.mkdir(parents=True, exist_ok=True)


def _replace_target_dir(staged_target: Path, target: Path, *, overwrite: bool) -> None:
    """Publish the staged directory, restoring the old one if the rename fails."""
    validated_download_path(staged_target.parent, staged_target.name)
    if not staged_target.is_dir():
        raise RuntimeError(f"Downloaded directory {staged_target} was not created.")
    # Re-assert the precondition: cheap, and guards against a racing writer that
    # created the target after the initial check but before this swap.
    _check_target_dir(target, overwrite=overwrite)
    if target.is_symlink():
        if not overwrite:
            raise RuntimeError(
                f"{target} already exists. Pass --overwrite to replace it."
            )
        target.unlink()
    if not target.exists():
        staged_target.rename(target)
        return
    if not overwrite:
        raise RuntimeError(f"{target} already exists. Pass --overwrite to replace it.")

    backup_dir = Path(
        tempfile.mkdtemp(prefix=".harbor-backup-", dir=staged_target.parent)
    )
    backup = backup_dir / "previous"
    try:
        target.rename(backup)
    except BaseException:
        backup_dir.rmdir()
        raise
    try:
        staged_target.rename(target)
    except BaseException:
        backup.rename(target)
        backup_dir.rmdir()
        raise
    shutil.rmtree(backup_dir)


class _ArchiveStream(gzip.GzipFile):
    """Read tar data sequentially, bounding metadata parsed before members yield."""

    def __init__(self, archive_bytes: bytes):
        super().__init__(fileobj=BytesIO(archive_bytes), mode="rb")
        self.metadata_bytes = 0
        self.member_metadata_bytes = 0
        self.reading_file = False

    def _charge_metadata(self, size: int) -> None:
        if size < 0:
            raise ValueError("Archive stream cannot seek backwards")
        self.metadata_bytes += size
        self.member_metadata_bytes += size
        if (
            self.metadata_bytes > _MAX_ARCHIVE_METADATA_BYTES
            or self.member_metadata_bytes > _MAX_ARCHIVE_METADATA_RECORD_BYTES
        ):
            raise ValueError("Archive metadata byte limit exceeded")

    @override
    def read(self, size: int | None = -1) -> bytes:
        if size is None or size < 0:
            raise ValueError("Archive stream requires bounded reads")
        if not self.reading_file:
            self._charge_metadata(size)
        return super().read(size)

    @override
    def tell(self) -> int:
        return super().seek(0, os.SEEK_CUR)

    @override
    def seek(self, offset: int, whence: int = os.SEEK_SET) -> int:
        if whence != os.SEEK_SET:
            raise ValueError("Archive stream requires absolute seeks")
        self._charge_metadata(offset - self.tell())
        return super().seek(offset, whence)


def _archive_member_path(output_dir: Path, name: str) -> Path:
    destination = output_dir
    relative = Path(name)
    if relative.anchor or ".." in relative.parts:
        raise ValueError(f"Unsafe archive member path: {name!r}")
    for part in relative.parts:
        destination /= part
        if destination.is_symlink():
            raise ValueError(f"Archive member path contains a symbolic link: {name!r}")
    return destination


def _extract_tarball(archive_bytes: bytes, output_dir: Path) -> None:
    if len(archive_bytes) > MAX_ARCHIVE_COMPRESSED_BYTES:
        raise ValueError("Archive compressed byte limit exceeded")
    if output_dir.is_symlink():
        raise ValueError("Archive output directory must not be a symbolic link")
    extracted_bytes = 0
    with (
        _ArchiveStream(archive_bytes) as stream,
        tarfile.open(fileobj=stream, mode="r:") as tar,
    ):
        # Python 3.12 lacks stream=True. Discard the cache as we read forward.
        cached_members: list[tarfile.TarInfo] = getattr(tar, "members")
        for count, member in enumerate(iter(tar.next, None), start=1):
            cached_members.clear()
            stream.member_metadata_bytes = 0
            if count > MAX_ARCHIVE_MEMBERS:
                raise ValueError("Archive member limit exceeded")
            filtered = tarfile.data_filter(member, str(output_dir))
            if filtered is None:
                continue
            destination = _archive_member_path(output_dir, filtered.name)
            if filtered.isdir():
                destination.mkdir(parents=True, exist_ok=True)
                continue
            if not filtered.isreg() or filtered.size < 0:
                raise ValueError(f"Unsupported archive member: {filtered.name!r}")
            if filtered.size > MAX_ARCHIVE_EXTRACTED_BYTES - extracted_bytes:
                raise ValueError("Archive extracted byte limit exceeded")
            destination.parent.mkdir(parents=True, exist_ok=True)
            source = tar.extractfile(filtered)
            if source is None:
                raise ValueError(f"Missing file data for {filtered.name!r}")
            stream.reading_file = True
            with source, destination.open("xb") as target_file:
                while chunk := source.read(_ARCHIVE_CHUNK_BYTES):
                    extracted_bytes += len(chunk)
                    if extracted_bytes > MAX_ARCHIVE_EXTRACTED_BYTES:
                        raise ValueError("Archive extracted byte limit exceeded")
                    target_file.write(chunk)
                if filtered.mode is not None:
                    if os.chmod in os.supports_fd:
                        os.chmod(target_file.fileno(), filtered.mode)
                    else:
                        destination.chmod(filtered.mode)
            stream.reading_file = False


def _read_bounded_regular_bytes(path: Path, max_bytes: int) -> bytes:
    if not stat.S_ISREG(path.lstat().st_mode):
        raise ValueError(f"Expected a regular file: {path}")
    flags = os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(path, flags)
    except OSError as exc:
        if exc.errno == errno.ELOOP:
            raise ValueError(
                f"Expected a regular file, not a symbolic link: {path}"
            ) from exc
        raise
    try:
        metadata = os.fstat(fd)
        if not stat.S_ISREG(metadata.st_mode):
            raise ValueError(f"Expected a regular file: {path}")
        if metadata.st_size > max_bytes:
            raise ValueError(f"File byte limit exceeded: {path}")
        with os.fdopen(fd, "rb", closefd=False) as source:
            data = source.read(max_bytes + 1)
        if len(data) > max_bytes:
            raise ValueError(f"File byte limit exceeded: {path}")
        return data
    finally:
        os.close(fd)


def _read_bounded_regular_text(path: Path, max_bytes: int) -> str:
    return _read_bounded_regular_bytes(path, max_bytes).decode("utf-8")


def _is_storage_not_found(exc: BaseException) -> bool:
    """A missing artifact permits reconstruction from available trials."""
    return isinstance(exc, (ApiError, StorageTransferError)) and exc.status_code == 404


def _write_json(path: Path, payload: Any) -> None:
    # `config` arrives from a jsonb column (already a dict); manifests are dicts
    # built here. ``default=str`` covers stray UUID/datetime values.
    path.write_text(json.dumps(payload, indent=4, default=str))


def _load_trial_result(result_path: Path) -> tuple[TrialResult | None, str]:
    """Parse a trial's ``result.json``, classifying why it's unusable if so."""
    try:
        result = TrialResult.model_validate_json(
            _read_bounded_regular_text(result_path, MAX_RESULT_JSON_BYTES)
        )
        return result, ""
    except FileNotFoundError:
        return None, "archive_missing_result_json"
    except (ValidationError, OSError, ValueError, RecursionError):
        return None, "archive_invalid_result_json"


def _build_job_stats(
    *,
    downloaded: list[_DownloadedTrial],
    trials: list[TrialDetail],
    missing_artifacts: list[_MissingTrial],
    n_total_trials: int,
) -> JobStats:
    """Assemble job stats from two distinct sources.

    Downloaded trial *results* carry rewards/tokens/exceptions, so they drive the
    eval aggregation and the completed/errored/cancelled counts. Trials we could
    not download contribute only their DB ``status``. Progress counts are set
    explicitly here rather than via :meth:`JobStats.update_progress_counts`,
    because this reconstructed view treats unrepresented planned trials — not the
    errored/cancelled ones — as the remaining "pending" work.
    """
    latest_downloads = [item for item in downloaded if _is_latest_retry(item.row)]
    latest_trials = [trial for trial in trials if _is_latest_retry(trial)]
    latest_missing = [
        trial for trial in missing_artifacts if _is_latest_retry(trial.row)
    ]
    stats = JobStats.from_trial_results([item.result for item in latest_downloads])
    stats.n_errored_trials += _count_status(
        [trial.row for trial in latest_missing], "failed"
    )
    stats.n_cancelled_trials += _count_status(
        [trial.row for trial in latest_missing], "canceled"
    )
    stats.n_running_trials = _count_status(latest_trials, "running")
    n_unrepresented_planned = max(n_total_trials - len(latest_trials), 0)
    stats.n_pending_trials = (
        _count_status(latest_trials, "pending") + n_unrepresented_planned
    )
    return stats


def _normalized_id(value: Any) -> str | None:
    try:
        return str(UUID(str(value)))
    except ValueError:
        return None


def _required_trial_id(value: Any) -> str:
    normalized = _normalized_id(value)
    if normalized is None:
        raise ValueError(f"Invalid trial ID: {value!r}")
    return normalized


def _archived_trial_id(trial_dir: Path) -> str | None:
    if trial_dir.is_symlink():
        return None
    try:
        payload = json.loads(
            _read_bounded_regular_text(trial_dir / "result.json", MAX_RESULT_JSON_BYTES)
        )
        return _normalized_id(payload.get("id")) if isinstance(payload, dict) else None
    except (OSError, ValueError, RecursionError):
        return None


def _archived_trial_dirs(job_dir: Path) -> dict[str, Path]:
    """Map trial IDs to the trial directories extracted from a job archive."""
    archived = {}
    if job_dir.is_symlink():
        return archived
    for child in job_dir.iterdir():
        if (
            not child.is_symlink()
            and child.is_dir()
            and (trial_id := _archived_trial_id(child)) is not None
        ):
            archived[trial_id] = child
    return archived


def _keep_unlisted_archived_trials(
    archive_dir: Path, target: Path, trials: list[TrialDetail]
) -> None:
    """Keep archived trials Hub does not list, dropping superseded attempts."""
    if archive_dir.is_symlink():
        return
    attempts = {
        _normalized_id(retry_id) for trial in trials for retry_id in trial.retry_ids
    }
    for child in archive_dir.iterdir():
        if (
            child.is_symlink()
            or not child.is_dir()
            or _archived_trial_id(child) in attempts
        ):
            continue
        destination = target / child.name
        if not (destination.exists() or destination.is_symlink()):
            child.rename(validated_download_path(target, child.name))


def _retry_position(trial: TrialDetail) -> tuple[int, int]:
    if trial.id not in trial.retry_ids:
        raise ValueError("Trial retry history does not include its own ID")
    retry_count = len(trial.retry_ids) - 1
    return retry_count - trial.retry_ids.index(trial.id), retry_count


def _is_latest_retry(trial: TrialDetail) -> bool:
    retry_index, retry_count = _retry_position(trial)
    return retry_index == retry_count


def _trial_destination(target: Path, trial: TrialDetail) -> Path:
    trial_name = trial.name
    retry_index, retry_count = _retry_position(trial)
    if retry_index == retry_count:
        return validated_download_path(target, trial_name)
    return validated_download_path(
        target, RETRY_DOWNLOAD_DIR, trial_name, f"retry-{retry_index}"
    )


def _build_manifest(
    *,
    job_id: UUID,
    job: JobDetail,
    reconstructed_from_trials: bool,
    trials: list[TrialDetail],
    downloaded: list[_DownloadedTrial],
    missing_artifacts: list[_MissingTrial],
    n_total_trials: int,
) -> dict[str, Any]:
    by_status = {
        status: [
            _trial_manifest_entry(trial)
            for trial in trials
            if _trial_status(trial) == status
        ]
        for status in ("failed", "canceled", "pending", "running")
    }
    return {
        "job_id": str(job_id),
        "job_name": job.name,
        "reconstructed_from_trials": reconstructed_from_trials,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "n_total_trials": n_total_trials,
        "n_trial_rows": len(trials),
        "n_trials_downloaded": len(downloaded),
        "n_trials_missing": len(missing_artifacts),
        "downloaded": [
            {
                **_trial_manifest_entry(item.row),
                "archive_size_bytes": item.archive_size_bytes,
            }
            for item in downloaded
        ],
        "missing": [
            _trial_manifest_entry(item.row, reason=item.reason)
            for item in missing_artifacts
        ],
        **by_status,
    }


def _write_synthetic_job_log(
    path: Path, *, job_id: UUID, trials: list[TrialDetail]
) -> None:
    lines = [
        "This job directory was reconstructed by `harbor jobs download`.",
        f"Job ID: {job_id}",
        f"Trial rows found: {len(trials)}",
        "Some trials may be missing when Hub had no downloadable trial archive.",
        "See download_manifest.json for reconstruction details.",
        "",
    ]
    path.write_text("\n".join(lines))


def _coerce_datetime(value: Any) -> datetime:
    if isinstance(value, datetime):
        return value
    if isinstance(value, str) and value:
        normalized = value.replace("Z", "+00:00")
        return datetime.fromisoformat(normalized)
    return datetime.now(timezone.utc)


def _coerce_optional_datetime(value: Any) -> datetime | None:
    if value is None:
        return None
    return _coerce_datetime(value)


def _trial_status(trial: TrialDetail) -> str:
    if trial.state == "finished":
        return "failed" if trial.error_type else "completed"
    return {
        "queued": "pending",
        "paused": "pending",
        "cancelling": "running",
        "cancelled": "canceled",
    }.get(trial.state, trial.state)


def _count_status(rows: list[TrialDetail], status: str) -> int:
    return sum(1 for row in rows if _trial_status(row) == status)


def _count_trial_dirs(job_dir: Path) -> int:
    if job_dir.is_symlink() or not job_dir.exists():
        return 0
    return sum(
        1 for child in job_dir.iterdir() if not child.is_symlink() and child.is_dir()
    )


def _trial_manifest_entry(
    trial: TrialDetail, *, reason: str | None = None
) -> dict[str, Any]:
    entry = {
        "id": trial.id,
        "trial_name": trial.name,
        "archive_path": trial.artifacts.get("archive"),
        "status": _trial_status(trial),
        "hosted_error": trial.error_type,
        "retry_index": _retry_position(trial)[0],
        "retry_count": _retry_position(trial)[1],
        "started_at": trial.started_at,
        "finished_at": trial.finished_at,
    }
    if reason is not None:
        entry["reason"] = reason
    return entry
