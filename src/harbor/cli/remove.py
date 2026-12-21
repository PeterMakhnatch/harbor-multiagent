"""Harbor dataset remove command — remove tasks from a dataset.toml manifest."""

import os
import stat
from pathlib import Path
from typing import Annotated

import typer
from rich.console import Console
from rich.markup import escape

from harbor.cli.add import _read_task_config, _validate_selector
from harbor.cli.utils import DATASET_RESOLUTION_ERRORS, run_async
from harbor.models.dataset.manifest import DatasetInfo, DatasetManifest
from harbor.registry.client.base import EmptyDatasetError

console = Console()


def _open_manifest(path: Path, flags: int) -> int:
    if not stat.S_ISREG(path.stat().st_mode):
        raise ValueError(f"{path} is not a regular file.")
    fd = os.open(
        path, flags | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_BINARY", 0)
    )
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise ValueError(f"{path} is not a regular file.")
    except BaseException:
        os.close(fd)
        raise
    return fd


def _read_manifest(path: Path) -> DatasetManifest:
    with os.fdopen(_open_manifest(path, os.O_RDONLY), "r", encoding="utf-8") as file:
        return DatasetManifest.from_toml(file.read())


def _write_manifest(path: Path, manifest: DatasetManifest) -> None:
    content = manifest.to_toml()
    with os.fdopen(_open_manifest(path, os.O_WRONLY), "w", encoding="utf-8") as file:
        file.write(content)
        file.flush()
        file.truncate()


def _resolve_target_manifest(
    from_dataset: Path,
) -> tuple[Path, DatasetManifest]:
    """Resolve --from to a dataset.toml path and load it."""
    from harbor.models.dataset.paths import DatasetPaths

    try:
        if from_dataset.is_dir():
            manifest_path = from_dataset / DatasetPaths.MANIFEST_FILENAME
        elif from_dataset.name == DatasetPaths.MANIFEST_FILENAME:
            manifest_path = from_dataset
        else:
            raise ValueError("Expected a dataset.toml file or directory.")
        return manifest_path, _read_manifest(manifest_path)
    except (OSError, ValueError) as e:
        console.print(
            f"[red]Error reading manifest from {escape(str(from_dataset))}: "
            f"{escape(str(e))}[/red]"
        )
        raise typer.Exit(1) from None


def _scan_task_names(directory: Path) -> list[str]:
    """Scan immediate subdirectories for task.toml files and collect task names."""
    from harbor.models.task.paths import TaskPaths

    names: list[str] = []
    for subdir in sorted(directory.iterdir()):
        if subdir.is_dir():
            config_path = subdir / TaskPaths.CONFIG_FILENAME
            if config_path.exists() or config_path.is_symlink():
                try:
                    config = _read_task_config(subdir)
                    if config.task is not None:
                        names.append(config.task.name)
                except (OSError, ValueError) as e:
                    console.print(
                        f"[yellow]Warning: Skipping {escape(subdir.name)}: "
                        f"{escape(str(e))}[/yellow]"
                    )
    return names


def _get_local_task_name(task_dir: Path) -> str:
    """Read task.toml in a directory and return the task name."""
    config = _read_task_config(task_dir)
    if config.task is None:
        raise ValueError(
            f"task.toml in {task_dir} must contain a [task] section with a name. "
            f"Run 'harbor task update {task_dir} --org <org>' to add one, "
            f"or 'harbor task update <parent-dir> --org <org> --scan' to update a directory of tasks."
        )
    return config.task.name


def _get_local_dataset_task_names(dataset_dir: Path) -> list[str]:
    """Read dataset.toml in a directory and return all task names."""
    from harbor.models.dataset.paths import DatasetPaths

    manifest = _read_manifest(dataset_dir / DatasetPaths.MANIFEST_FILENAME)
    return [t.name for t in manifest.tasks]


async def _collect_task_names_to_remove(
    package: str, scan: bool, manifest: DatasetManifest
) -> list[str]:
    """Resolve the package argument to a list of task names to remove."""
    from harbor.models.dataset.paths import DatasetPaths
    from harbor.models.task.paths import TaskPaths

    pkg_path = Path(package)

    # --scan mode: scan subdirectories for tasks
    if scan:
        if not pkg_path.is_dir():
            console.print(
                f"[red]Error: --scan requires a directory path. "
                f"'{escape(package)}' is not a directory.[/red]"
            )
            raise typer.Exit(1)
        names = _scan_task_names(pkg_path)
        if not names:
            console.print(f"[yellow]No tasks found in {escape(str(pkg_path))}[/yellow]")
        return names

    # Local path exists on filesystem
    if pkg_path.is_dir():
        task_config = pkg_path / TaskPaths.CONFIG_FILENAME
        if task_config.exists() or task_config.is_symlink():
            return [_get_local_task_name(pkg_path)]
        dataset_manifest = pkg_path / DatasetPaths.MANIFEST_FILENAME
        if dataset_manifest.exists() or dataset_manifest.is_symlink():
            return _get_local_dataset_task_names(pkg_path)
        if pkg_path.name == DatasetPaths.MANIFEST_FILENAME:
            raise ValueError(f"{pkg_path} is not a regular manifest file.")
        console.print(
            f"[yellow]Warning: {escape(str(pkg_path))} has no task.toml or dataset.toml. "
            f"Use --scan to search subdirectories.[/yellow]"
        )
        return []
    if pkg_path.name == DatasetPaths.MANIFEST_FILENAME and (
        pkg_path.exists()
        or pkg_path.is_symlink()
        or not DatasetInfo.is_valid_name_format(package)
    ):
        return _get_local_dataset_task_names(pkg_path.parent)

    # Not a local path — treat as org/name reference
    if "/" not in package:
        console.print(
            f"[red]Error: '{escape(package)}' is not a local path and not in org/name format.[/red]"
        )
        raise typer.Exit(1)

    org, short_name = package.split("/", 1)
    full_name = f"{org}/{short_name}"

    # Check if org/name directly matches a task in the manifest
    if any(t.name == full_name for t in manifest.tasks):
        return [full_name]

    # Not a direct task match — check the registry for a dataset
    from harbor.api.client import create_client
    from harbor.models.task.id import PackageTaskId
    from harbor.registry.client.package import PackageDatasetClient

    package_metadata = await create_client().packages.get(
        organization_name=org, name=short_name
    )
    pkg_type = package_metadata.type if package_metadata is not None else None
    if pkg_type is None:
        console.print(
            f"[red]Error: '{escape(full_name)}' is not in the manifest and was not found in the registry.[/red]"
        )
        raise typer.Exit(1)

    if pkg_type == "task":
        return [full_name]

    # It's a dataset — fetch metadata and extract task names
    client = PackageDatasetClient()
    dataset_ref = f"{full_name}@latest"
    metadata = await client.get_dataset_metadata(dataset_ref)
    if not metadata.task_ids:
        raise EmptyDatasetError(dataset_ref)
    task_names: list[str] = []
    for tid in metadata.task_ids:
        if isinstance(tid, PackageTaskId):
            task_names.append(f"{tid.org}/{tid.name}")
    return task_names


def _remove_tasks_by_name(
    manifest: DatasetManifest,
    names: list[str],
) -> list[str]:
    """Remove first matching task per name from manifest.tasks.

    Returns the list of names actually removed.
    """
    removed: list[str] = []
    for name in names:
        for i, task in enumerate(manifest.tasks):
            if task.name == name:
                manifest.tasks.pop(i)
                removed.append(name)
                break
    return removed


async def _remove_async(package: str, from_dataset: Path, scan: bool) -> None:
    """Core async logic for the remove command."""
    _validate_selector(package, "Package")
    manifest_path, manifest = _resolve_target_manifest(from_dataset)

    try:
        names_to_remove = await _collect_task_names_to_remove(package, scan, manifest)
    except (typer.Exit, typer.BadParameter):
        raise
    except DATASET_RESOLUTION_ERRORS as e:
        console.print(f"[red]Error: {escape(str(e))}. No tasks were removed.[/red]")
        raise typer.Exit(1) from None
    except Exception as e:
        console.print(
            f"[red]Error resolving '{escape(package)}': {escape(str(e))}[/red]"
        )
        raise typer.Exit(1) from None

    if not names_to_remove:
        console.print("[yellow]No matching tasks found.[/yellow]")
        return

    removed = _remove_tasks_by_name(manifest, names_to_remove)

    if not removed:
        console.print("[yellow]No matching tasks found.[/yellow]")
        return

    try:
        _write_manifest(manifest_path, manifest)
    except (OSError, ValueError) as e:
        console.print(
            f"[red]Error writing {escape(str(manifest_path))}: {escape(str(e))}[/red]"
        )
        raise typer.Exit(1) from None

    for name in removed:
        console.print(f"  [green]Removed: {escape(name)}[/green]")
    console.print(
        f"\nRemoved {len(removed)} task(s) from {escape(str(manifest_path))}."
    )


def remove_command(
    package: Annotated[
        str,
        typer.Argument(help="Package to remove (path or org/name)."),
    ],
    from_dataset: Annotated[
        str,
        typer.Option(
            "--from",
            help="Target dataset.toml or directory containing one.",
        ),
    ] = ".",
    scan: Annotated[
        bool,
        typer.Option(
            "--scan",
            help="Treat package as a directory and scan subdirs for tasks to remove.",
        ),
    ] = False,
) -> None:
    """Remove tasks from a dataset.toml manifest."""
    _validate_selector(str(from_dataset), "--from")
    run_async(_remove_async(package, Path(from_dataset), scan))
