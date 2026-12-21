import asyncio
import os
import re
import signal
import stat
import tempfile
import tomllib
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Annotated, Any

import toml
from rich.console import Console
from rich.markup import escape
from typer import BadParameter, Option, Typer

from harbor.cli.utils import run_async
from harbor.utils.path_safety import validate_output_path

if TYPE_CHECKING:
    from harbor.models.task.task import Task

admin_app = Typer(
    no_args_is_help=True,
    hidden=True,
    context_settings={"help_option_names": ["-h", "--help"]},
)
console = Console()
_MAX_FILE_BYTES = 4 * 1024 * 1024
_DOCKER_TIMEOUT_SECONDS = 1800
_IMAGE_COMPONENT = r"[a-z0-9]+(?:(?:[._]|__|-+)[a-z0-9]+)*"
_IMAGE_PATH = rf"{_IMAGE_COMPONENT}(?:/{_IMAGE_COMPONENT})*"
_HOST_LABEL = r"[a-zA-Z0-9]+(?:-+[a-zA-Z0-9]+)*"
_REGISTRY_HOST = rf"(?:{_HOST_LABEL}(?:\.{_HOST_LABEL})*|\[[a-fA-F0-9:]+\])"
_CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f]")


def _validate_text(value: str, name: str) -> None:
    if not value.strip() or _CONTROL.search(value):
        raise ValueError(f"{name} must not be blank or contain control characters")


def _literal(value: object, *, multiline: bool = False) -> str:
    return escape(
        _CONTROL.sub(
            lambda m: "\n" if multiline and m[0] == "\n" else f"\\x{ord(m[0]):02x}",
            str(value),
        )
    )


def _check_file_info(info: os.stat_result, path: Path) -> None:
    if not stat.S_ISREG(info.st_mode) or info.st_size > _MAX_FILE_BYTES:
        raise ValueError(f"Expected a regular file of at most 4 MiB: {path}")


def _validate_file(path: Path, root: Path) -> None:
    validate_output_path(path, root)
    _check_file_info(path.lstat(), path)


def _read_config(path: Path, root: Path) -> tuple[dict[str, Any], int]:
    _validate_file(path, root)
    flags = getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    with open(path, "rb", opener=lambda p, f: os.open(p, f | flags)) as file:
        info = os.fstat(file.fileno())
        _check_file_info(info, path)
        data = file.read(_MAX_FILE_BYTES + 1)
    if len(data) > _MAX_FILE_BYTES:
        raise ValueError("Config exceeds 4 MiB")
    config = tomllib.loads(data.decode())
    if not isinstance(config.get("environment", {}), dict):
        raise ValueError("Config environment must be a table")
    return config, stat.S_IMODE(info.st_mode)


def _write_config(path: Path, root: Path, config: dict[str, Any], mode: int) -> None:
    _validate_file(path, root)
    temporary: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=path.parent, delete=False
        ) as file:
            temporary = Path(file.name)
            toml.dump(config, file)
        os.chmod(temporary, mode)
        _validate_file(path, root)
        os.replace(temporary, path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def _validate_task_files(task_dir: Path, dockerfile_path: Path, root: Path) -> None:
    validate_output_path(task_dir, root)
    for part in task_dir.relative_to(root).parts:
        _validate_text(part, "Task directory")
    for path in (task_dir / "task.toml", dockerfile_path):
        _validate_file(path, task_dir)
    instruction = task_dir / "instruction.md"
    if instruction.exists() or instruction.is_symlink():
        _validate_file(instruction, task_dir)
    for path in task_dir.rglob(".harborignore"):
        _validate_file(path, task_dir)


async def _run_docker(
    cmd: list[str], env: dict[str, str] | None = None
) -> tuple[int | None, str]:
    process = await asyncio.create_subprocess_exec(
        *cmd,
        env=env,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
        start_new_session=os.name == "posix",
    )
    communication = asyncio.create_task(process.communicate())
    try:
        stdout, _ = await asyncio.wait_for(
            asyncio.shield(communication), timeout=_DOCKER_TIMEOUT_SECONDS
        )
    except (TimeoutError, asyncio.CancelledError):
        try:
            if os.name == "posix":
                os.killpg(process.pid, signal.SIGKILL)
            elif process.returncode is None:
                process.kill()
        except ProcessLookupError:
            pass
        await communication
        raise
    return process.returncode, stdout.decode(errors="replace")


@admin_app.command("upload-images")
def upload_images(
    tasks_dir: Annotated[
        str,
        Option(
            "-t",
            "--tasks-dir",
            help="Path to tasks directory.",
            show_default=True,
        ),
    ] = "tasks",
    registry: Annotated[
        str | None,
        Option(
            "-r",
            "--registry",
            help="Container registry (e.g., ghcr.io/laude-institute/terminal-bench).",
            show_default=False,
        ),
    ] = None,
    tag: Annotated[
        str | None,
        Option(
            "--tag",
            help="Tag to apply to images (default: YYYYMMDD).",
            show_default=False,
        ),
    ] = None,
    dry_run: Annotated[
        bool,
        Option(
            "--dry-run",
            help="Print what would be done without executing.",
        ),
    ] = False,
    task_filter: Annotated[
        str | None,
        Option(
            "-f",
            "--filter",
            help="Filter tasks by name (substring match).",
            show_default=False,
        ),
    ] = None,
    push: Annotated[
        bool,
        Option(
            "--push/--no-push",
            help="Push images to registry after building.",
        ),
    ] = True,
    delete: Annotated[
        bool,
        Option(
            "--delete/--no-delete",
            help="Delete local images after pushing.",
        ),
    ] = False,
    parallel: Annotated[
        int,
        Option(
            "-n",
            "--parallel",
            help="Number of images to build and push in parallel.",
            min=1,
        ),
    ] = 1,
    update_config: Annotated[
        bool,
        Option(
            "--update-config/--no-update-config",
            help="Update task.toml files with docker_image field after building.",
        ),
    ] = False,
    override_config: Annotated[
        bool,
        Option(
            "--override-config/--no-override-config",
            help="Override existing docker_image values in task.toml (requires --update-config).",
        ),
    ] = False,
):
    """Build and upload Docker images for tasks using docker compose.

    This command scans the tasks directory for tasks that have a Dockerfile
    in their environment directory, builds the Docker images for both linux/amd64
    and linux/arm64 platforms using docker-compose, and optionally pushes them
    to a container registry.

    Example:
        harbor admin upload-images --registry ghcr.io/laude-institute/harbor
        harbor admin upload-images --filter path-tracing --dry-run
        harbor admin upload-images -n 4 --registry ghcr.io/org/repo

    Note: Images are always built for both amd64 and arm64 platforms.
    """
    run_async(
        _upload_images_async(
            tasks_dir=tasks_dir,
            registry=registry,
            tag=tag,
            dry_run=dry_run,
            task_filter=task_filter,
            push=push,
            delete=delete,
            parallel=parallel,
            update_config=update_config,
            override_config=override_config,
        )
    )


async def _upload_images_async(
    tasks_dir: str | Path,
    registry: str | None,
    tag: str | None,
    dry_run: bool,
    task_filter: str | None,
    push: bool,
    delete: bool,
    parallel: int,
    update_config: bool,
    override_config: bool,
):
    """Async implementation of upload-images command."""
    from harbor.models.task.task import Task

    try:
        _validate_text(str(tasks_dir), "Tasks directory")
        tasks_dir = Path(tasks_dir)
        if task_filter is not None:
            _validate_text(task_filter, "Task filter")
        if registry is not None:
            _validate_text(registry, "Registry")
            registry = registry.rstrip("/")
            if not re.fullmatch(
                rf"(?:{_REGISTRY_HOST}(?::[0-9]+)?(?:/{_IMAGE_PATH})?|{_IMAGE_PATH})",
                registry,
            ):
                raise ValueError("Invalid container registry")
        if tag is not None and not re.fullmatch(
            r"[a-zA-Z0-9_][a-zA-Z0-9_.-]{0,127}", tag
        ):
            raise ValueError("Invalid image tag")
        if parallel < 1:
            raise ValueError("Parallelism must be at least 1")
    except ValueError as e:
        raise BadParameter(str(e)) from e
    if not tasks_dir.is_dir():
        console.print(
            f"[red]Error: Tasks directory not found: {_literal(tasks_dir)}[/red]"
        )
        return
    resolved_dir = tasks_dir.resolve()
    if resolved_dir != tasks_dir:
        try:
            _validate_text(str(resolved_dir), "Tasks directory")
        except ValueError as e:
            raise BadParameter(str(e), param_hint="--tasks-dir") from e
    tasks_dir = resolved_dir

    # Find all tasks with Dockerfiles
    tasks_with_dockerfiles = []
    for task_dir in tasks_dir.rglob("*"):
        if not task_dir.is_dir():
            continue

        dockerfile_path = task_dir / "environment" / "Dockerfile"
        task_toml_path = task_dir / "task.toml"

        if (dockerfile_path.exists() or dockerfile_path.is_symlink()) and (
            task_toml_path.exists() or task_toml_path.is_symlink()
        ):
            # Apply filter if specified
            if task_filter and task_filter not in task_dir.name:
                continue

            try:
                _validate_task_files(task_dir, dockerfile_path, tasks_dir)
                task = Task(task_dir)
                if not re.fullmatch(_IMAGE_PATH, task.name):
                    raise ValueError("Invalid task image name")
                tasks_with_dockerfiles.append((task, dockerfile_path))
            except Exception as e:
                console.print(
                    f"[yellow]Warning: Could not load task from {_literal(task_dir)}: {_literal(e)}[/yellow]"
                )

    if not tasks_with_dockerfiles:
        console.print("[yellow]No tasks with Dockerfiles found.[/yellow]")
        return

    console.print(
        f"[blue]Found {len(tasks_with_dockerfiles)} task(s) with Dockerfiles.[/blue]\n"
    )

    # Process tasks with parallelism limit
    semaphore = asyncio.Semaphore(parallel)

    async with asyncio.TaskGroup() as tg:
        tasks = [
            tg.create_task(
                _build_and_push_task(
                    task=task,
                    dockerfile_path=dockerfile_path,
                    registry=registry,
                    tag=tag,
                    dry_run=dry_run,
                    push=push,
                    delete=delete,
                    semaphore=semaphore,
                )
            )
            for task, dockerfile_path in tasks_with_dockerfiles
        ]

    # Collect results
    results = [task.result() for task in tasks]

    # Update task.toml files if requested
    config_updated_count = 0
    config_skipped_count = 0
    if update_config:
        console.print("\n[bold]Updating task.toml files...[/bold]\n")

        for (task, dockerfile_path), result in zip(tasks_with_dockerfiles, results):
            # Only update configs for successfully built/pushed tasks
            if not result["success"]:
                continue

            task_toml_path = task.paths.task_dir / "task.toml"
            image_name = result["image"]

            # Read the current task.toml
            try:
                config_dict, mode = _read_config(task_toml_path, tasks_dir)
            except (OSError, ValueError) as e:
                console.print(f"  [red]✗ Error reading config: {_literal(e)}[/red]\n")
                continue

            # Check if docker_image already exists
            current_docker_image = config_dict.get("environment", {}).get(
                "docker_image"
            )

            if current_docker_image and not override_config:
                console.print(
                    f"[yellow]Skipping config for {escape(task.name)} (already has docker_image: {_literal(current_docker_image)})[/yellow]"
                )
                config_skipped_count += 1
                continue

            console.print(f"[bold]Updating config:[/bold] {escape(task.name)}")
            console.print(f"  [bold]Config:[/bold] {_literal(task_toml_path)}")
            console.print(f"  [bold]Image:[/bold] {escape(image_name)}")

            if current_docker_image:
                console.print(
                    f"  [yellow]Previous:[/yellow] {_literal(current_docker_image)}"
                )

            if dry_run:
                console.print("  [yellow]Dry run - skipping update[/yellow]\n")
                continue

            # Update the config
            if "environment" not in config_dict:
                config_dict["environment"] = {}

            config_dict["environment"]["docker_image"] = image_name

            # Write back to task.toml
            try:
                _write_config(task_toml_path, tasks_dir, config_dict, mode)
                console.print("  [green]✓ Updated config[/green]\n")
                config_updated_count += 1
            except Exception as e:
                console.print(f"  [red]✗ Error updating config: {_literal(e)}[/red]\n")

    # Print summary
    console.print("\n[bold]Summary:[/bold]")
    success_count = sum(1 for r in results if r["success"])
    deleted_count = sum(1 for r in results if r.get("deleted", False))
    console.print(f"  Total: {len(results)}")
    console.print(f"  Success: {success_count}")
    console.print(f"  Failed: {len(results) - success_count}")
    if deleted_count > 0:
        console.print(f"  Deleted: {deleted_count}")
    if update_config:
        console.print(f"  Config Updated: {config_updated_count}")
        console.print(f"  Config Skipped: {config_skipped_count}")

    if dry_run:
        console.print(
            "\n[yellow]Dry run complete - no images were built or pushed.[/yellow]"
        )


async def _build_and_push_task(
    task: "Task",
    dockerfile_path: Path,
    registry: str | None,
    tag: str | None,
    dry_run: bool,
    push: bool,
    delete: bool,
    semaphore: asyncio.Semaphore,
) -> dict[str, Any]:
    """Build and optionally push a single task using docker compose."""
    async with semaphore:
        # Use YYYYMMDD format as default tag
        if tag is None:
            tag = datetime.now().strftime("%Y%m%d")

        # Generate image name
        if registry:
            registry = registry.rstrip("/")
            image_name = f"{registry}/{task.name}:{tag}"
        else:
            image_name = f"{task.name}:{tag}"

        console.print(f"[bold]Task:[/bold] {escape(task.name)}")
        console.print(f"[bold]Image:[/bold] {escape(image_name)}")

        if dry_run:
            console.print("[yellow]Dry run - skipping build[/yellow]\n")
            return {"task": task.name, "image": image_name, "success": True}

        # Find docker-compose.build.yaml
        compose_file = Path(__file__).parent / "docker-compose.build.yaml"

        if not compose_file.exists():
            console.print("[red]Error: docker-compose.build.yaml not found[/red]\n")
            return {"task": task.name, "image": image_name, "success": False}

        # Set up environment variables
        env = {
            **os.environ,
            "TASK_NAME": task.name,
            "REGISTRY": registry or "",
            "IMAGE_TAG": tag,
            "BUILD_CONTEXT": str(dockerfile_path.parent.absolute()),
        }

        # Build docker compose command
        safe_task_name = re.sub(r"[./_]", "-", task.name).lower()
        if safe_task_name[0].isdigit():
            safe_task_name = f"task-{safe_task_name}"

        project_name = f"harbor-build-{safe_task_name}"
        cmd = [
            "docker",
            "compose",
            "-f",
            str(compose_file),
            "-p",
            project_name,
            "build",
        ]

        if push:
            cmd.append("--push")

        console.print(f"[blue]Running: {_literal(' '.join(cmd))}[/blue]")

        # Execute docker compose
        try:
            returncode, stdout = await _run_docker(cmd, env=env)
        except (OSError, TimeoutError) as e:
            console.print(
                f"[red]✗ Build failed for {escape(task.name)}: {_literal(str(e) or type(e).__name__)}[/red]"
            )
            return {"task": task.name, "image": image_name, "success": False}

        if returncode != 0:
            console.print(f"[red]✗ Failed for {escape(task.name)}[/red]")
            console.print(f"[red]Output:[/red]\n{_literal(stdout, multiline=True)}\n")
            return {"task": task.name, "image": image_name, "success": False}

        status = "built and pushed" if push else "built"
        console.print(f"[green]✓ Successfully {status} {escape(image_name)}[/green]")

        # Delete local image if requested (only works for single-platform builds)
        deleted = False
        if delete and push:
            console.print(f"[blue]Deleting local image {escape(image_name)}...[/blue]")
            try:
                returncode, _ = await _run_docker(["docker", "rmi", "--", image_name])
                deleted = returncode == 0
            except (OSError, TimeoutError) as e:
                console.print(
                    f"[yellow]{_literal(str(e) or type(e).__name__)}[/yellow]"
                )
            if deleted:
                console.print(f"[green]✓ Deleted {escape(image_name)}[/green]\n")
            else:
                console.print(
                    f"[yellow]⚠ Failed to delete {escape(image_name)}[/yellow]\n"
                )
        else:
            console.print()

        return {
            "task": task.name,
            "image": image_name,
            "success": True,
            "deleted": deleted,
        }
