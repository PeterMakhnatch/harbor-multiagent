import os
from pathlib import Path

from pathspec import GitIgnoreSpec

from harbor.models.task.paths import read_task_metadata
from harbor.utils.file_selection import FileSelection, select_files
from harbor.utils.path_safety import validate_input_tree


class TaskFileFilter:
    """Select test and solution inputs using inherited .harborignore rules."""

    IGNORE_FILENAME = ".harborignore"
    _IGNORE_SCOPES = GitIgnoreSpec.from_lines(
        ("/tests/", "/solution/", "/steps/*/tests/", "/steps/*/solution/")
    )

    def __init__(self, task_dir: Path | str):
        self.task_dir = Path(task_dir).resolve()
        self._ignore_specs: dict[Path, GitIgnoreSpec] = {}

    def ignore_rules(self, directory: Path) -> GitIgnoreSpec | None:
        """Load directory rules, or return None outside supported ignore scopes."""
        relative_path = directory.relative_to(self.task_dir)
        if not self._IGNORE_SCOPES.match_file(relative_path.as_posix() + "/"):
            return None
        if directory in self._ignore_specs:
            return self._ignore_specs[directory]
        ignore_path = directory / self.IGNORE_FILENAME
        validate_input_tree(ignore_path, self.task_dir)
        try:
            patterns = read_task_metadata(ignore_path).splitlines()
        except (FileNotFoundError, NotADirectoryError):
            if ignore_path.is_symlink():
                raise ValueError(
                    f"Ignore rules must be a regular file: {ignore_path}"
                ) from None
            patterns = []
        spec = GitIgnoreSpec.from_lines(patterns)
        self._ignore_specs[directory] = spec
        return spec

    def _matches(self, path: Path) -> bool:
        relative_path = path.relative_to(self.task_dir)
        if relative_path.name == self.IGNORE_FILENAME:
            return True
        suffix = "/" if path.is_dir() else ""
        if not self._IGNORE_SCOPES.match_file(relative_path.as_posix() + suffix):
            return False

        specs: list[tuple[Path, GitIgnoreSpec]] = []
        candidate = self.task_dir
        for part in relative_path.parts:
            spec = self.ignore_rules(candidate)
            if spec is not None:
                specs.append((candidate, spec))
            candidate /= part
            suffix = "/" if candidate != path or path.is_dir() else ""
            if not self._IGNORE_SCOPES.match_file(
                candidate.relative_to(self.task_dir).as_posix() + suffix
            ):
                continue
            excluded = False
            for directory, spec in specs:
                match = spec.check_file(
                    candidate.relative_to(directory).as_posix() + suffix
                )
                if match.include is not None:
                    excluded = match.include
            if excluded:
                return True
        return False

    def is_excluded(self, path: Path) -> bool:
        """Match a task path and any task-internal symlink target."""
        logical_path = Path(os.path.abspath(path))
        if logical_path.is_relative_to(self.task_dir):
            if self._matches(logical_path):
                return True
        elif ".." not in path.parts:
            return False
        resolved = path.resolve()
        return (
            resolved != logical_path
            and resolved.is_relative_to(self.task_dir)
            and self._matches(resolved)
        )

    def require_included(self, path: Path) -> None:
        if self.is_excluded(path):
            logical_path = Path(os.path.abspath(path))
            if not logical_path.is_relative_to(self.task_dir):
                logical_path = path.resolve()
            relative_path = logical_path.relative_to(self.task_dir)
            raise ValueError(
                f"Required task input is excluded by {self.IGNORE_FILENAME}: "
                f"{relative_path.as_posix()}"
            )

    def select(self, source_dir: Path) -> FileSelection:
        """Validate and select a task input tree."""
        logical_path = Path(os.path.abspath(source_dir))
        if not logical_path.is_relative_to(self.task_dir):
            raise ValueError(f"Input paths must stay within the task: {source_dir}")
        if ".." in source_dir.parts:
            resolved = source_dir.resolve()
            if not resolved.is_relative_to(self.task_dir):
                raise ValueError(f"Input paths must stay within the task: {source_dir}")
            if resolved != logical_path.resolve():
                raise ValueError(
                    f"Input paths must not change targets during normalization: {source_dir}"
                )
        validate_input_tree(logical_path, self.task_dir, exclude=self.is_excluded)
        return select_files(logical_path, exclude=self.is_excluded)
