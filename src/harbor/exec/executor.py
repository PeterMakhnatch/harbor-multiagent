from __future__ import annotations

import os
import re
import shutil
import stat
import tempfile
import unicodedata
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path, PureWindowsPath
from urllib.parse import unquote, urlparse
from urllib.request import url2pathname

from harbor.cli.job_plugins import (
    PluginConfig,
    attach_job_plugins,
    finalize_job_plugins,
)
from harbor.compile.compiler import Compiler
from harbor.job import Job
from harbor.models.compile import CompileConfig, CompileEnvironment
from harbor.models.exec import (
    ExecConfig,
    ExecJobConfig,
    ExecReduceTaskConfig,
)
from harbor.models.job.config import JobConfig
from harbor.models.job.result import JobResult
from harbor.models.task.paths import TaskPaths
from harbor.models.trial.config import TaskConfig
from harbor.models.trial.paths import TrialPaths
from harbor.models.trial.result import TrialResult

REDUCE_ARTIFACTS_DIRNAME = "artifacts"
MAX_STAGED_ARTIFACT_BYTES = 4 * 1024**3
MAX_STAGED_ARTIFACT_ENTRIES = 100_000
MAX_STAGED_ARTIFACT_DEPTH = 64
_FD_COPY = (
    os.open in os.supports_dir_fd
    and os.scandir in os.supports_fd
    and hasattr(os, "O_NOFOLLOW")
    and hasattr(os, "O_DIRECTORY")
)
_READ_FLAGS = os.O_RDONLY | getattr(os, "O_BINARY", 0)
_READ_FLAGS |= getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)


def _has_control_chars(value: str) -> bool:
    return any(unicodedata.category(char) == "Cc" for char in value)


def _validate_artifact_name(name: str) -> None:
    if (
        not name.strip()
        or name in {".", ".."}
        or "/" in name
        or "\\" in name
        or PureWindowsPath(name).drive
        or _has_control_chars(name)
    ):
        raise ValueError("Unsafe artifact name: expected one path component.")


def _artifact_directory_exists(path: Path) -> bool:
    if path.is_symlink() or path.is_junction():
        raise ValueError(f"Artifact directories must not be symbolic links: {path}")
    if not path.exists():
        return False
    if not path.is_dir():
        raise ValueError(f"Expected an artifact directory: {path}")
    return True


def _validate_artifact_copy_roots(source: Path, destination: Path) -> None:
    source_root, destination_root = source.resolve(), destination.resolve()
    if source_root.is_relative_to(destination_root) or destination_root.is_relative_to(
        source_root
    ):
        raise ValueError("Artifact source and destination must not overlap.")


@contextmanager
def _open_artifact_directory(
    path: Path, parent_fd: int | None = None
) -> Iterator[int | None]:
    if not _FD_COPY:
        yield None
        return
    fd = os.open(
        path if parent_fd is None else path.name,
        _READ_FLAGS | os.O_DIRECTORY,
        dir_fd=parent_fd,
    )
    try:
        yield fd
    finally:
        os.close(fd)


@contextmanager
def _open_artifact_source(
    root: Path, root_fd: int | None, path: Path
) -> Iterator[tuple[int | None, os.stat_result]]:
    info = path.stat()
    if not (stat.S_ISDIR(info.st_mode) or stat.S_ISREG(info.st_mode)):
        raise ValueError(f"Expected regular artifact file or directory: {path}")
    if root_fd is None and stat.S_ISDIR(info.st_mode):
        yield None, info
        return
    fd = os.dup(root_fd) if root_fd is not None else os.open(path, _READ_FLAGS)
    try:
        if root_fd is not None:
            parts = path.relative_to(root).parts
            for index, part in enumerate(parts):
                flags = _READ_FLAGS
                if index < len(parts) - 1 or stat.S_ISDIR(info.st_mode):
                    flags |= os.O_DIRECTORY
                child_fd = os.open(part, flags, dir_fd=fd)
                os.close(fd)
                fd = child_fd
        opened = os.fstat(fd)
        if not os.path.samestat(info, opened) or (
            stat.S_IFMT(info.st_mode) != stat.S_IFMT(opened.st_mode)
        ):
            raise ValueError(f"Artifact changed while opening: {path}")
        yield fd, opened
    finally:
        os.close(fd)


class _ArtifactCopyBudget:
    def __init__(self) -> None:
        self.remaining_bytes = MAX_STAGED_ARTIFACT_BYTES
        self.remaining_entries = MAX_STAGED_ARTIFACT_ENTRIES

    def copy_tree(self, source: Path, destination: Path) -> None:
        if not _artifact_directory_exists(source):
            raise ValueError(f"Missing artifact directory: {source}")
        if _artifact_directory_exists(destination):
            raise ValueError(f"Artifact destination already exists: {destination}")
        _validate_artifact_copy_roots(source, destination)
        root = source.resolve()
        with (
            _open_artifact_directory(source) as root_fd,
            _open_artifact_directory(destination.parent) as target_fd,
        ):
            self._copy_node(root, root_fd, root, destination, target_fd, frozenset())

    def _copy_node(
        self,
        root: Path,
        root_fd: int | None,
        source: Path,
        destination: Path,
        target_fd: int | None,
        ancestors: frozenset[tuple[int, int]],
    ) -> None:
        self.remaining_entries -= 1
        if self.remaining_entries < 0:
            raise ValueError("Too many staged artifact entries.")
        try:
            resolved = source.resolve(strict=True)
        except (OSError, RuntimeError) as exc:
            raise ValueError(f"Invalid artifact path: {source}") from exc
        if not resolved.is_relative_to(root):
            raise ValueError(f"Artifact path escapes its source directory: {source}")
        with _open_artifact_source(root, root_fd, resolved) as (source_fd, info):
            if stat.S_ISDIR(info.st_mode):
                identity = (info.st_dev, info.st_ino)
                if identity in ancestors:
                    raise ValueError(f"Artifact directory link cycle: {source}")
                if len(ancestors) >= MAX_STAGED_ARTIFACT_DEPTH:
                    raise ValueError("Artifact directory nesting limit exceeded.")
                ancestors = ancestors | {identity}
                os.mkdir(
                    destination if target_fd is None else destination.name,
                    dir_fd=target_fd,
                )
                with (
                    _open_artifact_directory(destination, target_fd) as destination_fd,
                    os.scandir(resolved if source_fd is None else source_fd) as entries,
                ):
                    for entry in entries:
                        _validate_artifact_name(entry.name)
                        self._copy_node(
                            root,
                            root_fd,
                            resolved / entry.name,
                            destination / entry.name,
                            destination_fd,
                            ancestors,
                        )
                    self._copy_metadata(resolved, destination, destination_fd, info)
            else:
                if source_fd is None:
                    raise RuntimeError("Regular artifact file has no open descriptor.")
                self._copy_file(source_fd, resolved, destination, target_fd, info)

    def _copy_file(
        self,
        source_fd: int,
        source: Path,
        destination: Path,
        target_fd: int | None,
        info: os.stat_result,
    ) -> None:
        if info.st_size > self.remaining_bytes:
            raise ValueError("Staged artifacts exceed the byte limit.")
        destination_fd = os.open(
            destination if target_fd is None else destination.name,
            os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0),
            0o600,
            dir_fd=target_fd,
        )
        try:
            with (
                open(source_fd, "rb", closefd=False) as src,
                open(destination_fd, "wb", closefd=False) as dst,
            ):
                while chunk := src.read(min(1024**2, self.remaining_bytes + 1)):
                    if len(chunk) > self.remaining_bytes:
                        raise ValueError("Staged artifacts exceed the byte limit.")
                    dst.write(chunk)
                    self.remaining_bytes -= len(chunk)
            self._copy_metadata(source, destination, destination_fd, info)
        finally:
            os.close(destination_fd)

    @staticmethod
    def _copy_metadata(
        source: Path,
        destination: Path,
        destination_fd: int | None,
        info: os.stat_result,
    ) -> None:
        if _FD_COPY and destination_fd is not None:
            os.fchmod(destination_fd, stat.S_IMODE(info.st_mode))
            if os.utime in os.supports_fd:
                os.utime(destination_fd, ns=(info.st_atime_ns, info.st_mtime_ns))
        else:
            shutil.copystat(source, destination)


@dataclass(frozen=True)
class ExecPhaseResult:
    task_dirs: list[Path]
    job_dir: Path
    job_result: JobResult


@dataclass(frozen=True)
class ExecResult:
    map: ExecPhaseResult
    reduce: ExecPhaseResult | None = None


class Executor:
    """Execute a compile/job/reduce workflow from an ExecConfig."""

    def __init__(
        self,
        config: ExecConfig,
        *,
        plugin_configs: list[PluginConfig] | None = None,
    ):
        self.config = config
        self.plugin_configs = list(plugin_configs or [])

    async def execute(self) -> ExecResult:
        map_task_dirs = Compiler(self.config.map.compile).compile()
        map_result = await self._run_job(self.config.map.job, map_task_dirs)

        if self.config.reduce is None:
            return ExecResult(
                map=map_result,
            )

        reduce_task_dir = self._compile_reduce_task(
            self.config.reduce.task,
            map_result.job_result,
        )
        reduce_result = await self._run_job(
            self.config.reduce.job,
            [reduce_task_dir],
        )
        return ExecResult(
            map=map_result,
            reduce=reduce_result,
        )

    async def _run_job(
        self,
        config: ExecJobConfig,
        task_dirs: list[Path],
    ) -> ExecPhaseResult:
        job = await Job.create(self._job_config(config, task_dirs))
        plugins = await attach_job_plugins(job, self.plugin_configs)
        job_result = None
        try:
            job_result = await job.run()
        finally:
            result = (
                job_result
                if job_result is not None
                else getattr(job, "_job_result", None)
            )
            if result is not None:
                await finalize_job_plugins(plugins, result)
        return ExecPhaseResult(
            task_dirs=task_dirs,
            job_dir=job.job_dir,
            job_result=job_result,
        )

    def _job_config(self, config: ExecJobConfig, task_dirs: list[Path]) -> JobConfig:
        data = config.model_dump(exclude_none=True)
        data["tasks"] = [TaskConfig(path=task_dir) for task_dir in task_dirs]
        return JobConfig.model_validate(data)

    def _compile_reduce_task(
        self,
        config: ExecReduceTaskConfig,
        map_job_result: JobResult,
    ) -> Path:
        if not map_job_result.trial_results:
            raise ValueError("Cannot reduce a map job with no trial results.")

        with tempfile.TemporaryDirectory(prefix="harbor-exec-reduce-") as temp_dir:
            map_artifacts_dir = Path(temp_dir) / REDUCE_ARTIFACTS_DIRNAME
            map_artifacts_dir.mkdir()
            self._stage_map_artifacts(map_job_result.trial_results, map_artifacts_dir)

            reduce_task_dirs = Compiler(
                CompileConfig(
                    task_name_prefix=config.task_name,
                    output_dir=config.output_dir,
                    task_template=config.task_template,
                    artifacts=config.artifacts,
                    instructions=[config.instruction],
                    environments=[
                        CompileEnvironment(
                            docker_image=config.environment.docker_image,
                            workdir=config.environment.workdir,
                        )
                    ],
                    verifiers=[config.verifier] if config.verifier is not None else [],
                )
            ).compile()
            self._copy_map_artifacts_to_reduce_task(
                map_artifacts_dir,
                reduce_task_dirs,
            )

        if len(reduce_task_dirs) != 1:
            raise ValueError("Reduce task compilation must produce exactly one task.")
        return reduce_task_dirs[0]

    def _copy_map_artifacts_to_reduce_task(
        self,
        map_artifacts_dir: Path,
        reduce_task_dirs: list[Path],
    ) -> None:
        if len(reduce_task_dirs) != 1:
            raise ValueError("Reduce task compilation must produce exactly one task.")

        task_dir = reduce_task_dirs[0]
        if not _artifact_directory_exists(task_dir):
            raise ValueError(f"Missing reduce task directory: {task_dir}")
        environment = TaskPaths(task_dir).environment_dir
        if not _artifact_directory_exists(environment):
            environment.mkdir()
        target = environment / REDUCE_ARTIFACTS_DIRNAME
        if not _artifact_directory_exists(target):
            target.mkdir()

        if not _artifact_directory_exists(map_artifacts_dir):
            raise ValueError(f"Missing map artifact directory: {map_artifacts_dir}")
        _validate_artifact_copy_roots(map_artifacts_dir, target)
        budget = _ArtifactCopyBudget()
        for artifact_dir in map_artifacts_dir.iterdir():
            _validate_artifact_name(artifact_dir.name)
            if not _artifact_directory_exists(artifact_dir):
                raise ValueError(f"Missing map artifact directory: {artifact_dir}")
            destination = target / artifact_dir.name
            if _artifact_directory_exists(destination):
                shutil.rmtree(destination)
            budget.copy_tree(artifact_dir, destination)

    def _stage_map_artifacts(
        self,
        trial_results: list[TrialResult],
        destination_dir: Path,
    ) -> None:
        if not _artifact_directory_exists(destination_dir):
            raise ValueError(f"Missing staging directory: {destination_dir}")
        budget = _ArtifactCopyBudget()
        n_staged = 0
        for index, trial_result in enumerate(trial_results, start=1):
            trial_dir = self._trial_dir_from_uri(trial_result.trial_uri).resolve()
            target_name = self._trial_artifacts_dir_name(index, trial_result)
            if not _artifact_directory_exists(trial_dir):
                continue
            artifacts_dir = TrialPaths(trial_dir).artifacts_dir
            if not _artifact_directory_exists(artifacts_dir):
                continue

            budget.copy_tree(artifacts_dir, destination_dir / target_name)
            n_staged += 1

        if n_staged == 0:
            raise ValueError("Cannot reduce a map job with no trial artifacts.")

    @staticmethod
    def _trial_dir_from_uri(trial_uri: str) -> Path:
        if _has_control_chars(trial_uri):
            raise ValueError("Invalid control character in trial URI.")
        parsed = urlparse(trial_uri)
        if parsed.scheme != "file":
            raise ValueError(f"Expected file trial URI, got: {trial_uri}")
        uri_path = parsed.path
        if parsed.netloc and parsed.netloc.lower() != "localhost":
            _validate_artifact_name(unquote(parsed.netloc))
            uri_path = f"//{parsed.netloc}{parsed.path}"
        decoded = unquote(uri_path)
        path = Path(url2pathname(uri_path))
        if (
            parsed.params
            or parsed.query
            or parsed.fragment
            or _has_control_chars(decoded)
            or "\\" in decoded
            or ".." in decoded.split("/")
            or not path.is_absolute()
        ):
            raise ValueError("Unsafe trial URI path.")
        return path

    @staticmethod
    def _trial_artifacts_dir_name(index: int, trial_result: TrialResult) -> str:
        trial_name = trial_result.trial_name or "trial"
        _validate_artifact_name(trial_name)
        slug = re.sub(r"[^A-Za-z0-9_.-]+", "-", trial_name.strip().lower()).strip("-")
        return f"{index:04d}-{slug or 'trial'}"
