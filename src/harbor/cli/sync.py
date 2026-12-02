"""Sync command: update task and file digests in a dataset manifest."""

from __future__ import annotations

from harbor.api.packages import task_version

import asyncio
import hashlib
import os
import stat
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Annotated, BinaryIO, Iterator, Literal

from typer import Argument, Option, echo

if TYPE_CHECKING:
    from harbor.models.dataset.manifest import DatasetManifest

_MAX_FILE_BYTES = 4 * 1024 * 1024


@dataclass
class DigestChange:
    name: str
    old: str
    new: str
    source: str


def _resolve_inside(path: Path, root: Path) -> Path:
    try:
        resolved = path.resolve(strict=True)
    except RuntimeError as exc:
        raise ValueError(f"Cannot resolve {path}: {exc}") from exc
    if resolved == root or not resolved.is_relative_to(root):
        raise ValueError(f"{path} resolves outside {root}.")
    return resolved


def _check_file_stat(path: Path, info: os.stat_result) -> int:
    if not stat.S_ISREG(info.st_mode):
        raise ValueError(f"{path} is not a regular file.")
    if info.st_size > _MAX_FILE_BYTES:
        raise ValueError(f"{path} exceeds the 4 MiB file size limit.")
    return info.st_size


@contextmanager
def _open_file(
    path: Path, root: Path, mode: Literal["rb", "r+b"] = "rb"
) -> Iterator[tuple[BinaryIO, bytes]]:
    resolved = _resolve_inside(path, root)
    _check_file_stat(path, resolved.stat())
    flags = getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_NOFOLLOW", 0)
    with open(
        resolved, mode, opener=lambda name, mode: os.open(name, mode | flags)
    ) as handle:
        size = _check_file_stat(path, os.fstat(handle.fileno()))
        content = handle.read(size + 1)
        if len(content) > size:
            raise ValueError(f"{path} grew while reading.")
        yield handle, content


def _toml_text(content: bytes) -> str:
    return content.decode().replace("\r\n", "\n").replace("\r", "\n")


def sync_dataset(dataset_dir: Path) -> list[DigestChange]:
    """Sync local file and task digests in a dataset manifest.

    Resolves the manifest from *dataset_dir*, recomputes digests for local
    files and tasks, writes the updated manifest back, and returns the list
    of changes.
    """
    return _sync_dataset(dataset_dir)


def _sync_dataset(
    dataset_dir: Path, upgrade_concurrency: int | None = None
) -> list[DigestChange]:
    from harbor.models.dataset.manifest import DatasetManifest
    from harbor.models.dataset.paths import DatasetPaths

    dataset_dir = dataset_dir.resolve()
    manifest_path = dataset_dir / DatasetPaths.MANIFEST_FILENAME
    with _open_file(manifest_path, dataset_dir, "r+b") as (handle, content):
        manifest = DatasetManifest.from_toml(_toml_text(content))
        changes = _sync_digests(dataset_dir, manifest, upgrade_concurrency)
        content = manifest.to_toml().encode()
        current = _resolve_inside(manifest_path, dataset_dir).stat()
        if not os.path.samestat(os.fstat(handle.fileno()), current):
            raise ValueError(f"{manifest_path} changed while syncing.")
        handle.seek(0)
        handle.write(content)
        handle.truncate()
    return changes


def _local_task_index(dataset_dir: Path) -> dict[str, Path]:
    from harbor.models.task.config import TaskConfig
    from harbor.models.task.paths import TaskPaths

    local_tasks: dict[str, Path] = {}
    for child in sorted(dataset_dir.iterdir()):
        try:
            task_dir = _resolve_inside(child, dataset_dir)
            if not task_dir.is_dir():
                continue
            config_path = task_dir / TaskPaths.CONFIG_FILENAME
            with _open_file(config_path, task_dir) as (_, content):
                config = TaskConfig.model_validate_toml(_toml_text(content))
            if config.task and config.task.name:
                local_tasks[config.task.name] = task_dir
        except (ValueError, OSError):
            continue
    return local_tasks


def _sync_digests(
    dataset_dir: Path, manifest: DatasetManifest, upgrade_concurrency: int | None
) -> list[DigestChange]:
    from harbor.publisher.packager import Packager

    # Track changes
    changes: list[DigestChange] = []

    # Sync dataset-level files
    for file_ref in manifest.files:
        relative_path = Path(file_ref.path)
        if relative_path.is_absolute() or ".." in relative_path.parts:
            raise ValueError(f"Invalid referenced file path: {file_ref.path}")
        with _open_file(dataset_dir / relative_path, dataset_dir) as (_, content):
            new_digest = f"sha256:{hashlib.sha256(content).hexdigest()}"
        old_digest = file_ref.digest
        if old_digest != new_digest:
            changes.append(
                DigestChange(
                    name=f"\\[file] {file_ref.path}",
                    old=old_digest,
                    new=new_digest,
                    source="local",
                )
            )
            file_ref.digest = new_digest
        else:
            changes.append(
                DigestChange(
                    name=f"\\[file] {file_ref.path}",
                    old=old_digest,
                    new=new_digest,
                    source="unchanged",
                )
            )

    # Compute new digests for local tasks
    local_tasks = _local_task_index(dataset_dir)
    unique_names = list(dict.fromkeys(t.name for t in manifest.tasks))
    new_digests: dict[str, str] = {}
    for name in unique_names:
        if name in local_tasks:
            content_hash, _ = Packager.compute_content_hash(local_tasks[name])
            new_digests[name] = f"sha256:{content_hash}"

    if upgrade_concurrency is not None:
        from harbor.cli.utils import run_async

        missing = [name for name in unique_names if name not in local_tasks]
        if missing:
            new_digests.update(
                run_async(_fetch_registry_digests(missing, upgrade_concurrency))
            )

    # Apply new digests to manifest tasks
    for task_ref in manifest.tasks:
        name = task_ref.name
        old_digest = task_ref.digest

        if name in new_digests:
            new_digest = new_digests[name]
            if old_digest != new_digest:
                source = "local" if name in local_tasks else "registry"
                task_ref.digest = new_digest
                changes.append(
                    DigestChange(
                        name=name, old=old_digest, new=new_digest, source=source
                    )
                )
            else:
                source = "unchanged" if name in local_tasks else "skipped"
                changes.append(
                    DigestChange(
                        name=name, old=old_digest, new=new_digest, source=source
                    )
                )
        else:
            changes.append(
                DigestChange(
                    name=name, old=old_digest, new=old_digest, source="skipped"
                )
            )

    return changes


async def _fetch_registry_digests(
    registry_names: list[str], concurrency: int
) -> dict[str, str]:
    from harbor.api.client import create_client

    sem = asyncio.Semaphore(concurrency)

    async with create_client() as api:

        async def _lookup(name: str) -> tuple[str, str | None]:
            org, separator, short_name = name.partition("/")
            if not separator or not org or not short_name:
                echo(f"Warning: invalid registry task name: {name}")
                return name, None
            async with sem:
                try:
                    version = await task_version(
                        api, organization=org, name=short_name, ref="latest"
                    )
                    if version is not None:
                        return name, f"sha256:{version.content_hash}"
                    echo(f"Warning: registry task version not found for {name}")
                except Exception as exc:
                    echo(f"Warning: registry lookup failed for {name}: {exc}")
                return name, None

        async with asyncio.TaskGroup() as tg:
            tasks = [tg.create_task(_lookup(n)) for n in registry_names]
        results = (task.result() for task in tasks)
        return {name: digest for name, digest in results if digest is not None}


def sync_command(
    path: Annotated[
        Path,
        Argument(help="Path to dataset.toml or directory containing one."),
    ] = Path("."),
    upgrade: Annotated[
        bool,
        Option(
            "--upgrade", "-u", help="Also update registry tasks to their latest digest."
        ),
    ] = False,
    concurrency: Annotated[
        int,
        Option("--concurrency", "-c", help="Max concurrent registry lookups."),
    ] = 50,
) -> None:
    """Update task digests in a dataset manifest."""
    from harbor.models.dataset.paths import DatasetPaths

    if concurrency < 1:
        echo("Error: concurrency must be at least 1.")
        raise SystemExit(1)

    try:
        if path.name == DatasetPaths.MANIFEST_FILENAME and (
            path.is_symlink() or not path.is_dir()
        ):
            dataset_dir = path.parent
        elif path.is_dir():
            dataset_dir = path
        else:
            raise ValueError(f"{path} is not a valid path.")

        changes = _sync_dataset(dataset_dir, concurrency if upgrade else None)
    except (OSError, ValueError) as exc:
        echo(f"Error: {exc}")
        raise SystemExit(1) from exc

    _print_summary(changes, dataset_dir / DatasetPaths.MANIFEST_FILENAME)


def _print_summary(changes: list[DigestChange], manifest_path: Path) -> None:
    from rich.console import Console
    from rich.table import Table
    from rich.text import Text

    console = Console()
    table = Table()
    table.add_column("Task/File")
    table.add_column("Old Digest", max_width=20)
    table.add_column("New Digest", max_width=20)
    table.add_column("Source")
    table.add_column("Changed")

    updated_count = 0
    for c in changes:
        old_short = c.old[-12:] if c.old else "-"
        new_short = c.new[-12:] if c.new else "-"
        changed = c.old != c.new
        if changed:
            updated_count += 1
        name = c.name.removeprefix("\\") if c.name.startswith("\\[file] ") else c.name
        table.add_row(
            Text(name),
            Text(old_short),
            Text(new_short),
            Text(c.source),
            "[green]yes[/green]" if changed else "no",
        )

    console.print(table)
    echo(f"\nUpdated {updated_count} digest(s) in {manifest_path.name}.")
