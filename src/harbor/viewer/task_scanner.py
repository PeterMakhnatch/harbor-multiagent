"""Scanner for discovering task definitions in a folder."""

import stat
from contextlib import closing
from heapq import nsmallest
from pathlib import Path

from harbor.environments.definition import COMPOSE_FILE_NAME
from harbor.models.task.config import TaskConfig
from harbor.viewer.scanner import _entries, _file_ok, _read_text, _stat

_MAX_LIST_ENTRIES = 20_000


class TaskDefinitionScanner:
    """Scans a folder for task definitions."""

    def __init__(self, tasks_dir: Path):
        self.tasks_dir = tasks_dir

    def list_tasks(self) -> list[str]:
        """List all task names (directory names containing task.toml)."""
        return sorted(d.name for d in _entries(self.tasks_dir, ("task.toml",)))

    def get_task_config(self, name: str) -> TaskConfig | None:
        """Load task config from task.toml."""
        if (text := self.get_file_content(name, "task.toml")) is None:
            return None
        try:
            return TaskConfig.model_validate_toml(text)
        except Exception:
            return None

    def get_instruction(self, name: str) -> str | None:
        """Read instruction.md for a task.

        For multi-step tasks (no root instruction.md), concatenates each
        step's instruction under a `## Step N: <name>` header so the viewer
        renders them as a single Markdown body.
        """
        root = self.tasks_dir
        if _stat(root, name, "instruction.md") is not None:
            return self.get_file_content(name, "instruction.md")

        config = self.get_task_config(name)
        if config is None or not config.steps:
            return None

        sections: list[str] = []
        for i, step in enumerate(config.steps):
            content = _read_text(root, name, "steps", step.name, "instruction.md")
            if content is None:
                continue
            content = content.rstrip()
            sections.append(f"## Step {i + 1}: {step.name}\n\n{content}")

        if not sections:
            return None
        return "\n\n---\n\n".join(sections)

    def get_task_paths_info(self, name: str) -> dict[str, bool]:
        """Check which standard files/dirs exist for a task."""

        def exists(*parts: str, directory: bool = False) -> bool:
            st = _stat(self.tasks_dir, name, *parts)
            return bool(st and stat.S_ISDIR(st.st_mode)) if directory else _file_ok(st)

        instruction = _stat(self.tasks_dir, name, "instruction.md")
        config = self.get_task_config(name) if instruction is None else None
        steps = config.steps if config and config.steps else []
        return {
            "has_instruction": _file_ok(instruction)
            or any(exists("steps", step.name, "instruction.md") for step in steps),
            "has_config": exists("task.toml"),
            "has_environment": exists("environment", directory=True),
            "has_tests": exists("tests", directory=True),
            "has_solution": exists("solution", directory=True),
            "has_docker_compose": exists("environment", COMPOSE_FILE_NAME),
        }

    def get_file_content(self, name: str, rel_path: str) -> str | None:
        """Read a file within a task directory, with path traversal protection."""
        if not isinstance(rel_path, str):
            return None
        return _read_text(self.tasks_dir, name, *rel_path.split("/"))

    def list_files(self, name: str) -> list[dict[str, str | int | bool | None]]:
        """List all files in a task directory recursively."""
        files: list[dict[str, str | int | bool | None]] = []

        stack = [""]
        while stack and (limit := _MAX_LIST_ENTRIES - len(files)) > 0:
            relative_base = stack.pop()
            parts = relative_base.split("/") if relative_base else []
            with closing(_entries(self.tasks_dir, None, name, *parts)) as entries:
                for item in nsmallest(limit, entries, key=lambda entry: entry.name):
                    relative_path = (
                        f"{relative_base}/{item.name}" if relative_base else item.name
                    )
                    if item.is_dir(follow_symlinks=False):
                        files.append(
                            {
                                "path": relative_path,
                                "name": item.name,
                                "is_dir": True,
                                "size": None,
                            }
                        )
                        stack.append(relative_path)
                    else:
                        files.append(
                            {
                                "path": relative_path,
                                "name": item.name,
                                "is_dir": False,
                                "size": item.stat(follow_symlinks=False).st_size,
                            }
                        )
        files.sort(key=lambda entry: str(entry["path"]).split("/"))
        return files
