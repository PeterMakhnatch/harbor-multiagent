import math
import re
import stat
import traceback
from collections.abc import Mapping
from pathlib import Path
from typing import override

from harbor.agents.base import BaseAgent
from harbor.agents.capabilities import AgentCapabilities
from harbor.agents.installed.base import NonZeroAgentExitCodeError
from harbor.environments.base import BaseEnvironment
from harbor.models.agent.context import AgentContext
from harbor.models.agent.name import AgentName
from harbor.models.task.config import TaskOS
from harbor.models.task.task import Task
from harbor.models.trial.paths import EnvironmentPaths, TrialPaths
from harbor.utils.env import is_sensitive_env_key, resolve_env_vars
from harbor.utils.file_staging import selected_directory
from harbor.utils.scripts import (
    build_execution_command,
    needs_chmod,
    quote_shell_arg,
)


def _validate_directory(path: Path, field: str, *, must_exist: bool) -> Path:
    try:
        if path == "":
            raise ValueError(f"{field} must be a valid directory path")
        path = Path(path)
        if "\x00" in str(path):
            raise ValueError(f"{field} must be a valid directory path")
        if not stat.S_ISDIR(path.stat().st_mode):
            raise ValueError(f"{field} must be a directory")
    except FileNotFoundError:
        if must_exist or path.is_symlink():
            raise ValueError(f"{field} must be an existing directory") from None
    except (TypeError, OSError):
        raise ValueError(f"{field} must be a valid directory path") from None
    return path


def _validate_env(env: Mapping[str, str] | None, field: str) -> None:
    if env is None:
        return
    if not isinstance(env, Mapping):
        raise ValueError(f"{field} must be a mapping of environment variables")
    for key, value in env.items():
        if not isinstance(key, str) or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", key):
            raise ValueError(f"{field} keys must be valid environment variable names")
        if not isinstance(value, str) or "\x00" in value:
            raise ValueError(f"{field} values must be strings without NUL bytes")


class OracleAgent(BaseAgent):
    _ORACLE_LOG_FILE = "oracle.txt"
    capabilities = AgentCapabilities(windows=True)

    @staticmethod
    @override
    def name() -> str:
        return AgentName.ORACLE.value

    def __init__(
        self,
        logs_dir: Path,
        task_dir: Path,
        trial_paths: TrialPaths,
        model_name: str | None = None,
        extra_env: dict[str, str] | None = None,
        agent_timeout_sec: float | None = None,
        **kwargs,
    ):
        logs_dir = _validate_directory(logs_dir, "logs_dir", must_exist=False)
        task_dir = _validate_directory(task_dir, "task_dir", must_exist=True)
        if agent_timeout_sec is not None and (
            not isinstance(agent_timeout_sec, (int, float))
            or isinstance(agent_timeout_sec, bool)
            or (
                isinstance(agent_timeout_sec, float)
                and not math.isfinite(agent_timeout_sec)
            )
            or agent_timeout_sec <= 0
        ):
            raise ValueError("agent_timeout_sec must be finite and positive")
        _validate_env(extra_env, "extra_env")
        super().__init__(
            logs_dir=logs_dir,
            model_name=model_name,
            extra_env=extra_env,
            **kwargs,
        )
        self._task = Task(task_dir)
        self._trial_paths = trial_paths  # For writing oracle.txt
        self._agent_timeout_sec = (
            math.ceil(agent_timeout_sec) if agent_timeout_sec is not None else None
        )
        self._step_index = 0

    @override
    def version(self) -> str:
        return "1.0.0"

    @override
    async def setup(self, environment: BaseEnvironment) -> None:
        return

    def _resolve_solution_paths(self) -> tuple[Path, Path]:
        task_os = self._task.config.environment.os
        steps = self._task.config.steps or []
        if steps and self._step_index < len(steps):
            step_name = steps[self._step_index].name
            step_solution_dir = self._task.paths.step_solution_dir(step_name)
            if step_solution_dir.exists():
                discovered = self._task.paths.discovered_step_solve_path_for(
                    step_name, task_os
                )
                if discovered is not None:
                    return step_solution_dir, discovered
                raise FileNotFoundError(
                    "No OS-compatible solution script found for step "
                    f"'{step_name}': expected "
                    f"{self._task.paths.step_solve_path_for(step_name, task_os)}"
                )

        # Use OS-aware discovery for single-step tasks (e.g. solve.bat on Windows)
        discovered = self._task.paths.discovered_solve_path_for(task_os)
        if discovered is not None:
            return self._task.paths.solution_dir, discovered
        return self._task.paths.solution_dir, self._task.paths.solve_path_for(task_os)

    def _relative_solve_path(self, solution_dir: Path, solve_path: Path) -> Path:
        if not solve_path.exists():
            raise FileNotFoundError(f"Solution script not found: {solve_path}")
        if not solve_path.is_file():
            raise ValueError("Solution script must be a regular file")
        relative_path = solve_path.relative_to(solution_dir)
        if ".." in relative_path.parts or not solve_path.resolve().is_relative_to(
            solution_dir.resolve()
        ):
            raise ValueError("Solution script must stay within the solution directory")
        path = relative_path.as_posix()
        if any(ord(char) < 32 for char in path) or (
            self._task.config.environment.os == TaskOS.WINDOWS
            and any(char in path for char in "\\:")
        ):
            raise ValueError("Invalid solution script path")
        if solve_path.is_symlink():
            self._validate_script_links(solution_dir, relative_path)
        return relative_path

    def _validate_script_links(self, root: Path, relative: Path) -> None:
        # Upload preserves links. Each hop must still work after root is relocated.
        current = root
        pending = list(reversed(relative.parts))
        links = 0
        while pending:
            name = pending.pop()
            if name == "..":
                if current == root:
                    raise ValueError(
                        "Solution script links must stay inside the solution"
                    )
                current = current.parent
                continue
            child = current / name
            if child.is_symlink():
                target = child.readlink()
                links += 1
                if (
                    links > 40
                    or target.anchor
                    or (
                        self._task.config.environment.os == TaskOS.WINDOWS
                        and any("\\" in part or ":" in part for part in target.parts)
                    )
                ):
                    raise ValueError(
                        "Solution script links must be portable and relative"
                    )
                pending.extend(reversed(target.parts))
            else:
                current = child

    def _solution_env(self) -> dict[str, str]:
        env = self._task.config.solution.env
        _validate_env(env, "solution.env")
        try:
            resolved = resolve_env_vars(env)
        except ValueError:
            raise ValueError("Failed to resolve solution.env") from None
        _validate_env(resolved, "solution.env")
        return resolved

    def _error_contains_secret(
        self, error: Exception, solution_env: dict[str, str]
    ) -> bool:
        secrets = {value for value in self._extra_env.values() if value}
        secrets.update(
            value
            for key, value in solution_env.items()
            if value and is_sensitive_env_key(key)
        )
        if not secrets:
            return False
        text = "".join(traceback.format_exception(error, limit=0))
        return any(value in text or repr(value)[1:-1] in text for value in secrets)

    @override
    async def run(
        self,
        instruction: str,
        environment: BaseEnvironment,
        context: AgentContext,
    ) -> None:
        solution_env: dict[str, str] = {}
        try:
            env_paths = EnvironmentPaths.for_os(environment.os)
            host_oracle_path = self._trial_paths.agent_dir / self._ORACLE_LOG_FILE
            container_oracle_path = env_paths.agent_dir / self._ORACLE_LOG_FILE

            solution_dir, solve_path = self._resolve_solution_paths()

            relative_path = self._relative_solve_path(solution_dir, solve_path)
            task_os = self._task.config.environment.os
            container_solve_path = str(
                env_paths.solution_dir / relative_path.as_posix()
            )

            command = build_execution_command(
                container_solve_path,
                stdout_path=str(container_oracle_path),
                task_os=task_os,
            )

            solution_env = self._solution_env()
            self._task.file_filter.require_included(solve_path)
            selection = self._task.file_filter.select(solution_dir)
            with selected_directory(selection) as source_dir:
                if source_dir != solution_dir:
                    self._relative_solve_path(source_dir, source_dir / relative_path)
                await environment.upload_dir(
                    source_dir=source_dir,
                    target_dir=str(env_paths.solution_dir),
                )

            if needs_chmod(container_solve_path):
                await environment.exec(
                    command=f"chmod +x {quote_shell_arg(container_solve_path, task_os)}",
                    user="root",
                )

            # Keep the task's solution.env authoritative over the agent extra_env
            # overlay the trial scopes around this run: the reference solution's
            # declared env must win for a faithful oracle execution. Scoping it
            # here layers it above that overlay.
            with environment.scoped_exec_env(solution_env):
                result = await environment.exec(
                    command=command,
                    env={"DEBIAN_FRONTEND": "noninteractive"},
                    timeout_sec=self._agent_timeout_sec,
                )

            if not environment.is_path_mounted(container_oracle_path, host_oracle_path):
                try:
                    await environment.download_file(
                        source_path=str(container_oracle_path),
                        target_path=host_oracle_path,
                    )
                except Exception:
                    self.logger.error("Failed to download %s", self._ORACLE_LOG_FILE)

        except Exception as error:
            if self._error_contains_secret(error, solution_env):
                raise RuntimeError(
                    "Oracle operation failed; error details redacted"
                ) from None
            raise
        else:
            if result.return_code != 0:
                exit_code_path = self._trial_paths.agent_dir / "exit-code.txt"
                exit_code_path.write_text(str(result.return_code))
                raise NonZeroAgentExitCodeError(
                    f"Oracle solution exited with code {result.return_code}"
                )
        finally:
            if self._task.has_steps:
                self._step_index += 1
