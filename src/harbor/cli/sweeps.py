from __future__ import annotations

import json
import math
import os
import stat
from collections.abc import Iterator
from pathlib import Path
from typing import Annotated, cast

import yaml
from typer import Option, Typer

from harbor.cli.utils import run_async
from harbor.models.job.config import JobConfig
from harbor.models.trial.config import TaskConfig

sweeps_app = Typer(
    no_args_is_help=True, context_settings={"help_option_names": ["-h", "--help"]}
)

_MAX_FILE_BYTES = 16 * 1024 * 1024


def _read_regular_file(path: Path) -> bytes:
    flags = (
        os.O_RDONLY
        | getattr(os, "O_NONBLOCK", 0)
        | getattr(os, "O_NOFOLLOW", 0)
        | getattr(os, "O_BINARY", 0)
    )
    fd = os.open(path, flags)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            raise ValueError(f"{path} is not a regular file")
        if info.st_size > _MAX_FILE_BYTES:
            raise ValueError(f"{path} exceeds {_MAX_FILE_BYTES} bytes")

        # Use the size as a read hint, not a guarantee that the file cannot grow.
        remaining = _MAX_FILE_BYTES + 1
        read_size = info.st_size + 1
        chunks: list[bytes] = []
        while remaining:
            chunk = os.read(fd, read_size)
            if not chunk:
                return b"".join(chunks)
            chunks.append(chunk)
            remaining -= len(chunk)
            read_size = min(remaining, 64 * 1024)
        raise ValueError(f"{path} exceeds {_MAX_FILE_BYTES} bytes")
    finally:
        os.close(fd)


def _positive_reward(value: object) -> bool:
    if isinstance(value, bool):
        return False
    if isinstance(value, int):
        return value > 0
    return isinstance(value, float) and math.isfinite(value) and value > 0


def _has_successful_reward(verifier_result: object) -> bool:
    if not isinstance(verifier_result, dict):
        return False
    rewards = verifier_result.get("rewards")
    if isinstance(rewards, dict) and rewards:
        if "reward" in rewards:
            return _positive_reward(rewards["reward"])
        return any(_positive_reward(value) for value in rewards.values())
    return _positive_reward(verifier_result.get("reward"))


def _successful_tasks(job_dir: Path, known_task: str | None = None) -> Iterator[str]:
    for trial_dir in sorted(job_dir.iterdir()):
        if trial_dir.is_symlink() or not trial_dir.is_dir():
            continue
        result_path = trial_dir / "result.json"
        try:
            obj = json.loads(_read_regular_file(result_path))
            if not isinstance(obj, dict):
                print(f"[sweeps] Ignoring non-object result in {result_path}")
                continue
            if not _has_successful_reward(obj.get("verifier_result")):
                continue
            if known_task is not None:
                yield known_task
                return
            task_name = obj.get("task_name")
            if not isinstance(task_name, str) or not task_name:
                task_name = trial_dir.name.split("__", 1)[0]
            yield task_name
        except FileNotFoundError:
            continue
        except (ValueError, OSError, RecursionError) as e:
            print(f"[sweeps] Error processing {result_path}: {e}")


def _load_hints(path: Path) -> dict[str, str]:
    try:
        hints = json.loads(_read_regular_file(path))
    except (ValueError, OSError, RecursionError) as e:
        raise ValueError(f"Invalid --hints-file: {e}") from e
    if not isinstance(hints, dict) or not all(
        isinstance(key, str) and isinstance(value, str) for key, value in hints.items()
    ):
        raise ValueError(
            "--hints-file must be a JSON object mapping strings to strings"
        )
    return cast(dict[str, str], hints)


@sweeps_app.command("run")
def run_sweeps(
    config_path: Annotated[
        Path, Option("-c", "--config", help="Job config file (json or yaml)")
    ],
    sweeps: Annotated[
        int,
        Option("--max-sweeps", help="Max number of sweeps to run"),
    ] = 3,
    trials_per_task: Annotated[
        int,
        Option("--trials-per-task", help="Trials per task per sweep"),
    ] = 2,
    add_hint: Annotated[
        str | None,
        Option("--hint", help="Optional generic hint string to pass to agent kwargs"),
    ] = None,
    hints_file: Annotated[
        Path | None,
        Option(
            "--hints-file",
            help="JSON file mapping task name -> hint string",
            show_default=False,
        ),
    ] = None,
    export_repo: Annotated[
        str | None,
        Option(
            "--export-repo",
            help="Repo to push DatasetDict with success/failure splits",
            show_default=False,
        ),
    ] = None,
    export_repo_success: Annotated[
        str | None,
        Option(
            "--export-repo-success",
            help="Repo to push ONLY successes when using --export-separate",
            show_default=False,
        ),
    ] = None,
    export_repo_failure: Annotated[
        str | None,
        Option(
            "--export-repo-failure",
            help="Repo to push ONLY failures when using --export-separate",
            show_default=False,
        ),
    ] = None,
    push: Annotated[
        bool,
        Option("--push/--no-push", help="Push exported datasets to HF Hub"),
    ] = False,
    export_splits: Annotated[
        bool,
        Option(
            "--export-splits/--export-separate",
            help="Push one repo with splits vs two separate repos",
        ),
    ] = True,
):
    """Run successive sweeps, dropping tasks with ≥1 success each sweep.

    At the end, export traces for all sweeps as a DatasetDict with 'success' and 'failure' splits
    when --export-repo is provided and --push is set.
    """
    if isinstance(sweeps, bool) or not isinstance(sweeps, int) or sweeps <= 0:
        raise ValueError("sweeps (--max-sweeps) must be a positive integer")
    if (
        isinstance(trials_per_task, bool)
        or not isinstance(trials_per_task, int)
        or trials_per_task <= 0
    ):
        raise ValueError(
            "trials_per_task (--trials-per-task) must be a positive integer"
        )

    export_target: str | tuple[str, str] | None = None
    if push:
        if export_splits:
            if not export_repo:
                raise ValueError("--export-splits requires --export-repo <org/name>")
            export_target = export_repo
        else:
            if not (export_repo_success and export_repo_failure):
                raise ValueError(
                    "--export-separate requires --export-repo-success and --export-repo-failure"
                )
            export_target = (export_repo_success, export_repo_failure)

    # Load base config
    suffix = config_path.suffix.lower()
    if suffix in (".yaml", ".yml"):
        data = yaml.safe_load(_read_regular_file(config_path))
        if not isinstance(data, dict):
            raise ValueError("YAML job config must be a mapping (dict)")
        base_config = JobConfig.model_validate(data)
    elif suffix == ".json":
        base_config = JobConfig.model_validate_json(_read_regular_file(config_path))
    else:
        raise ValueError(f"Unsupported config file format: {config_path.suffix}")

    # Apply sweep-specific overrides
    base_config.n_attempts = trials_per_task

    if add_hint is not None:
        # Merge the hint into each agent's kwargs
        for ag in base_config.agents:
            ag.kwargs = {**(ag.kwargs or {}), "hint": add_hint}

    remaining_tasks: list[TaskConfig] = base_config.tasks.copy()
    job_dirs: list[Path] = []

    # Load per-task hints if provided
    hints_map = _load_hints(hints_file) if hints_file is not None else {}

    from harbor.job import Job

    # Single event loop for the whole sweep. Previously each sweep iteration
    # called `run_async` and created a fresh event loop — any singletons
    # (supabase client, httpx pool) bound to the first loop were stranded
    # when it closed, causing intermittent "Event loop is closed" failures
    # in later iterations as soon as anything touched Supabase.
    async def _run_sweep_iteration(cfg: JobConfig) -> Path:
        j = await Job.create(cfg)
        await j.run()
        return cast(Path, j.job_dir)

    async def _run_all_sweeps() -> None:
        nonlocal remaining_tasks
        for sweep_idx in range(1, sweeps + 1):
            if not remaining_tasks:
                print("[sweeps] All tasks succeeded; stopping early.")
                break

            succeeded_by_task: set[str] = set()

            if hints_map:
                # Run one job per task to inject per-task hint into agent kwargs
                print(
                    f"[sweeps] Starting sweep {sweep_idx} with per-task hints; {len(remaining_tasks)} tasks"
                )
                for task in remaining_tasks:
                    task_name = task.get_task_id().get_name()
                    cfg = base_config.model_copy(deep=True)
                    cfg.tasks = [task]
                    cfg.job_name = (
                        f"{base_config.job_name}.sweep-{sweep_idx}.{task_name}"
                    )
                    hint_val = hints_map.get(task_name)
                    if hint_val is not None:
                        for ag in cfg.agents:
                            ag.kwargs = {**(ag.kwargs or {}), "hint": hint_val}

                    job_dir = await _run_sweep_iteration(cfg)
                    job_dirs.append(job_dir)
                    succeeded_by_task.update(_successful_tasks(job_dir, task_name))
            else:
                # Single job across all remaining tasks
                cfg = base_config.model_copy(deep=True)
                cfg.tasks = remaining_tasks
                cfg.job_name = f"{base_config.job_name}.sweep-{sweep_idx}"
                print(
                    f"[sweeps] Starting sweep {sweep_idx} with {len(cfg.tasks)} tasks, {cfg.n_attempts} trials/task"
                )

                job_dir = await _run_sweep_iteration(cfg)
                job_dirs.append(job_dir)
                succeeded_by_task.update(_successful_tasks(job_dir))

            # Filter remaining tasks for next sweep
            before = len(remaining_tasks)
            remaining_tasks = [
                t
                for t in remaining_tasks
                if t.get_task_id().get_name() not in succeeded_by_task
            ]
            print(
                f"[sweeps] Sweep {sweep_idx} complete. Tasks: {before} -> {len(remaining_tasks)} remaining"
            )

    run_async(_run_all_sweeps())

    # Export traces at the end
    # Merge all job dirs and export success/failure splits
    if export_target is not None:
        try:
            from datasets import Dataset, DatasetDict, concatenate_datasets
        except ImportError as exc:
            from harbor.utils.optional_import import MissingExtraError

            raise MissingExtraError(
                package="datasets",
                extra="huggingface",
                hint="Required for trace export to HuggingFace datasets.",
            ) from exc

        from harbor.utils.traces_utils import export_traces as _export_traces

        print("[sweeps] Exporting success/failure splits to HF")
        success_parts: list[Dataset] = []
        failure_parts: list[Dataset] = []
        for jd in job_dirs:
            ds_s = _export_traces(
                jd,
                recursive=True,
                episodes="last",
                to_sharegpt=False,
                push=False,
                verbose=False,
                success_filter="success",
            )
            ds_f = _export_traces(
                jd,
                recursive=True,
                episodes="last",
                to_sharegpt=False,
                push=False,
                verbose=False,
                success_filter="failure",
            )
            if not isinstance(ds_s, Dataset) or not isinstance(ds_f, Dataset):
                raise TypeError("Expected a Dataset for each exported split")
            if len(ds_s) > 0:
                success_parts.append(ds_s)
            if len(ds_f) > 0:
                failure_parts.append(ds_f)

        def combine(parts: list[Dataset]) -> Dataset:
            if not parts:
                return Dataset.from_list([])
            if len(parts) == 1:
                return parts[0]
            return concatenate_datasets(parts)

        ds_success = combine(success_parts)
        ds_failure = combine(failure_parts)
        if isinstance(export_target, str):
            dd = DatasetDict({"success": ds_success, "failure": ds_failure})
            dd.push_to_hub(export_target)
            print(f"[sweeps] Pushed splits to {export_target}")
        else:
            success_repo, failure_repo = export_target
            if len(ds_success) > 0:
                ds_success.push_to_hub(success_repo)
                print(f"[sweeps] Pushed successes to {success_repo}")
            else:
                print("[sweeps] No successes to push")
            if len(ds_failure) > 0:
                ds_failure.push_to_hub(failure_repo)
                print(f"[sweeps] Pushed failures to {failure_repo}")
            else:
                print("[sweeps] No failures to push")
    else:
        print("[sweeps] Skipping push; set --push and --export-repo to upload.")
