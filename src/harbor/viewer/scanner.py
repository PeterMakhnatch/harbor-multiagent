"""Scanner for discovering jobs and trials in a folder."""

import json
import logging
import os
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from pathlib import Path
from stat import S_ISDIR, S_ISREG
from typing import Any, cast

from harbor.models.job.config import JobConfig
from harbor.models.job.result import JobResult
from harbor.models.trial.config import TrialConfig
from harbor.models.trial.result import TrialResult

logger = logging.getLogger(__name__)

_MAX_SCANNER_FILE_BYTES = 32 * 1024 * 1024
_HAS_OPENAT = os.open in os.supports_dir_fd and os.scandir in os.supports_fd


def _valid_segment(name: str) -> bool:
    if not isinstance(name, str) or name in ("", ".", ".."):
        return False
    return not any(char in name for char in "/\\\0")


@contextmanager
def _dir_fd(root: Path | int, parts: tuple[str, ...], *, parent=False) -> Iterator[int]:
    if not _HAS_OPENAT or not all(map(_valid_segment, parts)):
        raise OSError("No safe directory path")
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_NONBLOCK
    fd = os.dup(root) if isinstance(root, int) else os.open(root, flags)
    try:
        for part in parts[:-1] if parent else parts:
            child = os.open(part, flags, dir_fd=fd)
            os.close(fd)
            fd = child
        yield fd
    finally:
        os.close(fd)


def _file_ok(st: os.stat_result | None) -> bool:
    return bool(st and S_ISREG(st.st_mode) and st.st_size <= _MAX_SCANNER_FILE_BYTES)


def _read_text(root: Path, *parts: str) -> str | None:
    name = parts[-1]
    with suppress(OSError, ValueError), _dir_fd(root, parts, parent=True) as parent:
        before = os.lstat(name, dir_fd=parent)
        if not _file_ok(before):
            return None
        fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
        with os.fdopen(fd, "rb") as file:
            st = os.fstat(fd)
            if not _file_ok(st) or not os.path.samestat(before, st):
                return None
            data = file.read(st.st_size + 1)
            if len(data) == before.st_size == st.st_size == os.fstat(fd).st_size:
                return data.decode("utf-8")
    return None


def _stat(root: Path | int, *parts: str) -> os.stat_result | None:
    with suppress(OSError, ValueError), _dir_fd(root, parts, parent=True) as fd:
        return os.lstat(parts[-1], dir_fd=fd)
    return None


def _entries(root: Path, markers: tuple[str, ...] | None, *parts: str):
    with suppress(OSError, ValueError), _dir_fd(root, parts) as fd:
        with os.scandir(fd) as entries:
            for item in entries:
                with suppress(OSError):
                    if not _valid_segment(item.name) or item.is_symlink():
                        continue
                    mode = item.stat(follow_symlinks=False).st_mode
                    if S_ISDIR(mode) and markers:
                        if not any(_file_ok(_stat(fd, item.name, m)) for m in markers):
                            continue
                    if S_ISDIR(mode) or (markers is None and S_ISREG(mode)):
                        yield item


def _normalize_viewer_job_config(data: Any) -> Any:
    # Temporary compatibility patch for hosted configs that stored numeric
    # dataset refs; remove once platform persists these as strings.
    if not isinstance(data, dict):
        return data

    config_data = cast(dict[str, Any], data)
    datasets = config_data.get("datasets")
    if not isinstance(datasets, list):
        return data

    for dataset in datasets:
        if not isinstance(dataset, dict):
            continue
        dataset_data = cast(dict[str, Any], dataset)
        for key in ("version", "ref"):
            value = dataset_data.get(key)
            if isinstance(value, int) and not isinstance(value, bool):
                dataset_data[key] = str(value)

    return data


class JobScanner:
    """Scans a folder for job and trial data."""

    def __init__(self, jobs_dir: Path):
        self.jobs_dir = jobs_dir

    def list_jobs(self) -> list[str]:
        """List all job names (directory names) in the jobs folder."""
        return sorted(
            (d.name for d in _entries(self.jobs_dir, ())),
            reverse=True,  # Most recent first
        )

    def get_job_config(self, job_name: str) -> JobConfig | None:
        """Load job config from disk."""
        if (text := _read_text(self.jobs_dir, job_name, "config.json")) is None:
            return None
        try:
            return JobConfig.model_validate(
                _normalize_viewer_job_config(json.loads(text))
            )
        except Exception:
            logger.warning("Failed to parse job config for %s", job_name)
            return None

    def get_job_result(self, job_name: str) -> JobResult | None:
        """Load job result from disk."""
        if (text := _read_text(self.jobs_dir, job_name, "result.json")) is None:
            return None
        try:
            return JobResult.model_validate_json(text)
        except Exception:
            logger.warning("Failed to parse job result for %s", job_name)
            return None

    def list_trials(self, job_name: str) -> list[str]:
        """List all trial names in a job folder."""
        return sorted(
            d.name
            for d in _entries(self.jobs_dir, ("config.json", "result.json"), job_name)
        )

    def get_trial_config(self, job_name: str, trial_name: str) -> TrialConfig | None:
        """Load trial config from disk."""
        text = _read_text(self.jobs_dir, job_name, trial_name, "config.json")
        if text is None:
            return None
        try:
            return TrialConfig.model_validate_json(text)
        except Exception:
            logger.warning(
                "Failed to parse trial config for %s/%s", job_name, trial_name
            )
            return None

    def get_trial_result(self, job_name: str, trial_name: str) -> TrialResult | None:
        """Load trial result from disk."""
        text = _read_text(self.jobs_dir, job_name, trial_name, "result.json")
        if text is None:
            return None
        try:
            return TrialResult.model_validate_json(text)
        except Exception:
            logger.warning(
                "Failed to parse trial result for %s/%s", job_name, trial_name
            )
            return None
