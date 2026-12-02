"""Export server jobs through the same Hub uploader as CLI jobs."""

from pathlib import Path
from tempfile import TemporaryDirectory
from unicodedata import category
from uuid import UUID

from harbor.auth.errors import AuthenticationError
from harbor.auth.organization_selection import OrganizationSelectionError
from harbor.models.job.result import JobResult, JobStats
from harbor.models.trial.paths import TrialPaths
from harbor.server.database import JobRecord, RolloutRecord
from harbor.server.models import APIError, UploadJobRequest
from harbor.server.storage import Storage
from harbor.upload.uploader import Uploader
from harbor.utils.logger import logger


class _UploadError(APIError):
    """An upload error whose message is safe to return to the caller."""


def _checked_path(path: Path, root: Path) -> Path:
    resolved = path.resolve()
    if resolved == root or not resolved.is_relative_to(root) or resolved != path:
        raise _UploadError("invalid_input", "Invalid Hub upload staging path.")
    return resolved


async def upload_job(
    job: JobRecord,
    rollouts: list[RolloutRecord],
    storage: Storage,
    request: UploadJobRequest,
) -> None:
    # A private staging directory keeps uploads independent of execution files
    # and of concurrent uploads. Retries can share names, but never IDs.
    if (
        not job.name.strip()
        or job.name in {".", ".."}
        or Path(job.name).name != job.name
        or "\\" in job.name
        or any(category(char) == "Cc" for char in job.name)
    ):
        raise APIError("invalid_input", "Invalid Hub upload job name.")
    if any(not isinstance(rollout.id, UUID) for rollout in rollouts):
        raise APIError("invalid_input", "Invalid Hub upload rollout ID.")
    try:
        with TemporaryDirectory(prefix="harbor-upload-") as temporary:
            root = Path(temporary).resolve()
            directory = _checked_path(root / job.name, root)
            directory.mkdir()
            lock_path = directory / "lock.json"
            await storage.download(job.lock_uri, lock_path)
            _checked_path(directory, root)
            _checked_path(lock_path, directory)
            latest = {}
            for rollout in rollouts:
                result = rollout.result
                if result is None:
                    raise _UploadError("conflict", "A rollout result is missing.", 409)
                paths = TrialPaths(
                    trial_dir=_checked_path(directory / str(rollout.id), directory)
                )
                await storage.download(rollout.uri, paths.trial_dir)
                _checked_path(paths.trial_dir, directory)
                _checked_path(paths.config_path, paths.trial_dir).write_text(
                    result.config.model_dump_json()
                )
                _checked_path(paths.lock_path, paths.trial_dir).write_text(
                    rollout.lock.model_dump_json()
                )
                _checked_path(paths.result_path, paths.trial_dir).write_text(
                    result.model_dump_json()
                )
                latest[rollout.rollout_request_id] = result

            # JobResult is only the Hub archive format, not new server state.
            job_result = JobResult(
                id=job.id,
                started_at=job.started_at or job.created_at,
                updated_at=job.updated_at,
                finished_at=job.finished_at,
                n_total_trials=len(latest),
                stats=JobStats.from_trial_results(
                    list(latest.values()),
                    n_total_trials=len(latest),
                    n_retries=len(rollouts) - len(latest),
                ),
            )
            (directory / "config.json").write_text(job.config.model_dump_json())
            (directory / "result.json").write_text(job_result.model_dump_json())
            uploaded = await Uploader().upload_job(
                directory,
                visibility=request.visibility,
                org=request.org,
            )
            if uploaded.n_trials_failed:
                raise _UploadError(
                    "upload_failed",
                    f"{uploaded.n_trials_failed} rollout uploads failed. Retry the upload to complete it.",
                    502,
                )
    except _UploadError:
        raise
    except OrganizationSelectionError:
        logger.debug(
            "Hub organization selection failed for job %s", job.id, exc_info=True
        )
        raise APIError(
            "invalid_input",
            "Could not select a Harbor Hub organization for the upload.",
        ) from None
    except AuthenticationError:
        logger.debug("Hub authentication failed for job %s", job.id, exc_info=True)
        raise APIError(
            "hub_authentication_required",
            "Authenticate with Harbor Hub on the API server before uploading.",
            502,
        ) from None
    except Exception:
        logger.debug("Hub upload failed for job %s", job.id, exc_info=True)
        raise APIError(
            "upload_failed", "Could not upload the job to Harbor Hub.", 502
        ) from None
