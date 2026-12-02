import io
import os
import re
import stat
import warnings
from pathlib import Path
from typing import override

from harbor.models.task.config import TaskConfig, _validate_compose_service_name
from harbor.models.task.file_filter import TaskFileFilter
from harbor.models.task.paths import TaskPaths
from harbor.models.task.step_name import validate_step_name
from harbor.models.task.verifier_mode import resolve_verifier_environment_definition

# Matches canary lines: HTML comments (<!-- ...canary... -->) or hash comments (# ...canary...)
_CANARY_LINE_RE = re.compile(r"^(<!--.*canary.*-->|#.*canary.*)$", re.IGNORECASE)
_MAX_TASK_TEXT_BYTES = 4 * 1024 * 1024


def _open_task_text(path: str, flags: int) -> int:
    return os.open(
        path, flags | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_NOCTTY", 0)
    )


def _read_task_text(path: Path) -> str:
    with open(path, "rb", opener=_open_task_text) as file:
        info = os.fstat(file.fileno())
        if not stat.S_ISREG(info.st_mode):
            raise ValueError(f"Task input must be a regular file: {path}")
        if info.st_size > _MAX_TASK_TEXT_BYTES:
            raise ValueError(f"Task input exceeds 4 MiB: {path}")
        data = file.read(info.st_size + 1)
        if info.st_size < len(data) <= _MAX_TASK_TEXT_BYTES:
            data += file.read(_MAX_TASK_TEXT_BYTES + 1 - len(data))
    if len(data) > _MAX_TASK_TEXT_BYTES:
        raise ValueError(f"Task input exceeds 4 MiB: {path}")
    with io.TextIOWrapper(io.BytesIO(data)) as text:
        return text.read()


def _seat_instruction_path(paths: TaskPaths, seat: str) -> Path:
    try:
        if _validate_compose_service_name(seat) != seat:
            raise ValueError(f"Invalid seat name: {seat!r}")
        validate_step_name(f"{seat}.md")
    except ValueError as error:
        raise ValueError(f"Invalid seat name: {seat!r}") from error
    path = paths.seat_instruction_path(seat)
    instructions_dir = (paths.task_dir / "instructions").resolve()
    if instructions_dir == paths.task_dir or not instructions_dir.is_relative_to(
        paths.task_dir
    ):
        raise ValueError(f"Seat instruction must stay within task instructions: {path}")
    resolved = path.resolve()
    if resolved == instructions_dir or not resolved.is_relative_to(instructions_dir):
        raise ValueError(f"Seat instruction must stay within task instructions: {path}")
    return resolved


def strip_canary(text: str) -> str:
    """Strip canary marker lines from the beginning of instruction text.

    Canary strings are data-provenance markers embedded in benchmark files to prevent
    training-data contamination. They should not be shown to agents. This function
    removes leading lines that match common canary comment formats (HTML comments or
    hash comments containing the word "canary"), plus any blank lines that follow.
    """
    lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    idx = 0
    # Remove leading canary comment lines
    while idx < len(lines) and _CANARY_LINE_RE.match(lines[idx].strip()):
        idx += 1
    # Remove any blank lines immediately after the canary block
    while idx < len(lines) and lines[idx].strip() == "":
        idx += 1
    return "\n".join(lines[idx:])


class Task:
    """
    Represents a task with the following directory structure:

    ├── instruction.md
    ├── task.toml
    ├── environment/
    │   ├── [docker-compose.yaml | Dockerfile | singularity-compose.yaml | etc.]
    │   └── ...
    ├── solution/         # copied to container @ /solution by OracleAgent
    │   ├── solve.{sh,ps1,cmd,bat}
    │   └── ...
    └── tests/            # copied to container @ /tests by Evaluator
        ├── test.{sh,ps1,cmd,bat}
        └── ...
    """

    def __init__(
        self,
        task_dir: Path | str,
        extra_instruction_paths: list[Path] | None = None,
        disable_verification: bool = False,
        extra_instructions: list[str] | None = None,
    ):
        """
        Initialize a Task from a directory path.

        Args:
            task_dir: Path to the task directory
            extra_instruction_paths: Optional files whose contents are appended
                to the task instruction (before ``extra_instructions``).
            disable_verification: Skip host-side verifier artifact checks.
            extra_instructions: Optional inline strings appended to the task
                instruction (after any file contents).
        """
        self._task_dir = Path(task_dir).resolve()
        self.extra_instruction_paths = extra_instruction_paths or []
        self.extra_instructions = list(extra_instructions or [])
        self._extra_instructions = self._read_extra_instructions()
        self.paths = TaskPaths(self._task_dir)
        self.file_filter = TaskFileFilter(self._task_dir)
        self.config = TaskConfig.model_validate_toml(
            _read_task_text(self.paths.config_path)
        )
        self._validate_input_paths(
            self.config, self.paths, file_filter=self.file_filter
        )
        if self.config.task is not None:
            self.name = self.config.task.name
        else:
            self.name = self.paths.task_dir.name

        if not disable_verification:
            self._validate_tests(self.config, self.paths, file_filter=self.file_filter)
        if self.has_steps or self.config.agents:
            self.instruction = ""
        else:
            self.instruction = self._append_extra_instructions(
                strip_canary(_read_task_text(self.paths.instruction_path)),
            )

    @property
    def short_name(self) -> str:
        """Task name without registry org prefix, for resource naming (e.g. snapshots)."""
        if self.config.task is not None:
            return self.config.task.short_name
        return self.name

    @staticmethod
    def is_valid_dir(
        task_dir: Path | str,
        disable_verification: bool = False,
    ) -> bool:
        """Return whether a directory is a valid task directory.

        This is the config-aware task validation entrypoint. ``TaskPaths``
        only knows filesystem conventions; this method owns checks that need
        the parsed task config, such as effective verifier OS selection.
        """
        paths = TaskPaths(task_dir)

        try:
            config = TaskConfig.model_validate_toml(_read_task_text(paths.config_path))
            if (
                not config.environment.docker_image
                and not paths.environment_dir.is_dir()
            ):
                return False
            Task._validate_input_paths(config, paths)
        except (OSError, ValueError, RuntimeError):
            return False

        if disable_verification:
            if config.steps:
                return all(
                    paths.step_dir(step.name).exists()
                    and paths.step_instruction_path(step.name).exists()
                    for step in config.steps
                )
            return bool(config.agents) or paths.instruction_path.exists()

        try:
            Task._validate_tests(config, paths)
        except (OSError, ValueError, RuntimeError):
            return False
        return True

    @staticmethod
    def _validate_input_paths(
        config: TaskConfig,
        paths: TaskPaths,
        *,
        file_filter: TaskFileFilter | None = None,
    ) -> None:
        file_filter = file_filter or TaskFileFilter(paths.task_dir)
        # Containment is required even when verifier checks are disabled.
        for step in config.steps or []:
            paths.step_dir(step.name)
            paths.step_instruction_path(step.name)
            paths.validate_input_tree(
                paths.step_dir(step.name), exclude=file_filter.is_excluded
            )
        paths.validate_input_tree(paths.tests_dir, exclude=file_filter.is_excluded)
        paths.validate_input_tree(paths.solution_dir, exclude=file_filter.is_excluded)
        Task._validate_seats(config, paths)

    @staticmethod
    def _validate_seats(config: TaskConfig, paths: TaskPaths) -> None:
        """Each seat needs instructions/<seat>.md."""
        for seat in config.agents:
            if not _seat_instruction_path(paths, seat).is_file():
                raise FileNotFoundError(
                    f"Seat {seat!r} has no instruction: expected instructions/{seat}.md"
                )

    @staticmethod
    def _validate_tests(
        config: TaskConfig,
        paths: TaskPaths,
        *,
        file_filter: TaskFileFilter | None = None,
    ) -> None:
        """Raise FileNotFoundError if host artifacts required at runtime are missing."""
        file_filter = file_filter or TaskFileFilter(paths.task_dir)
        if not config.steps:
            if not config.agents and not paths.instruction_path.exists():
                raise FileNotFoundError(
                    f"Task directory {paths.task_dir} is missing instruction.md."
                )
            definition = resolve_verifier_environment_definition(config, paths)
            if definition is not None and definition.bundled_tests:
                return
            verifier_os = definition.config.os if definition else config.environment.os
            test_path = paths.discovered_test_path_for(verifier_os)
            if test_path is None:
                expected = paths.test_path_for(verifier_os).relative_to(paths.task_dir)
                raise FileNotFoundError(
                    f"Task directory {paths.task_dir} declares [environment].os = "
                    f"{verifier_os.value!r} but does not contain "
                    f"{expected.as_posix()}."
                )
            file_filter.require_included(test_path)
            return

        for step_cfg in config.steps:
            step_dir = paths.step_dir(step_cfg.name)
            if not step_dir.exists():
                raise FileNotFoundError(f"Step directory not found: {step_dir}")
            instruction = paths.step_instruction_path(step_cfg.name)
            if not instruction.exists():
                raise FileNotFoundError(f"Step instruction not found: {instruction}")

            definition = resolve_verifier_environment_definition(
                config, paths, step_cfg
            )
            if definition is not None and definition.bundled_tests:
                continue

            verifier_os = definition.config.os if definition else config.environment.os
            step_test = paths.discovered_step_test_path_for(step_cfg.name, verifier_os)
            shared_test = paths.discovered_test_path_for(verifier_os)
            test_path = step_test or shared_test
            if test_path is None:
                expected_step = paths.step_test_path_for(
                    step_cfg.name, verifier_os
                ).relative_to(paths.task_dir)
                expected_shared = paths.test_path_for(verifier_os).relative_to(
                    paths.task_dir
                )
                raise FileNotFoundError(
                    f"Task directory {paths.task_dir} declares [environment].os = "
                    f"{config.environment.os.value!r} but step {step_cfg.name!r} "
                    "does not contain an OS-compatible test script. Expected "
                    f"{expected_step.as_posix()} or {expected_shared.as_posix()}."
                )
            file_filter.require_included(test_path)

    def _read_extra_instructions(self) -> list[str]:
        extra_instructions: list[str] = []
        for path in self.extra_instruction_paths:
            try:
                extra_instructions.append(_read_task_text(path.expanduser()))
            except FileNotFoundError as error:
                raise FileNotFoundError(
                    f"Extra instruction file not found: {path}"
                ) from error
        extra_instructions.extend(self.extra_instructions)
        return extra_instructions

    def _append_extra_instructions(self, instruction: str) -> str:
        return "\n\n".join([instruction, *self._extra_instructions])

    @property
    def has_steps(self) -> bool:
        return bool(self.config.steps)

    def step_instruction(self, step_name: str) -> str:
        path = self.paths.step_instruction_path(step_name)
        return self._append_extra_instructions(
            strip_canary(_read_task_text(path)),
        )

    def seat_instruction(self, seat: str) -> str:
        path = _seat_instruction_path(self.paths, seat)
        return self._append_extra_instructions(strip_canary(_read_task_text(path)))

    @property
    def checksum(self) -> str:
        """Generate a deterministic hash for the task based on its entire directory content.

        This property will be deprecated soon. Use ``TrialLock.task.digest`` from
        the trial lock when you need the durable content hash for a task.
        """
        warnings.warn(
            "Task.checksum will be deprecated soon. Use TrialLock.task.digest "
            "from the trial lock when you need the task content hash.",
            DeprecationWarning,
            stacklevel=2,
        )
        from dirhash import Filter, dirhash_impl
        from scantree import RecursionPath

        file_filter = self.file_filter
        task_dir = self._task_dir

        class TaskChecksumFilter(Filter):
            @override
            def include(self, recursion_path: RecursionPath) -> bool:
                return not file_filter.is_excluded(task_dir / recursion_path.relative)

        return dirhash_impl(self._task_dir, "sha256", filter_=TaskChecksumFilter())

    @property
    def task_dir(self) -> Path:
        """Public accessor for the task directory."""
        return self._task_dir
