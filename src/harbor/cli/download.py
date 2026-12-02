from pathlib import Path
from stat import S_ISDIR
from typing import Annotated
from unicodedata import category

import typer
from rich.console import Console
from rich.markup import escape

from harbor.cli.utils import DATASET_RESOLUTION_ERRORS, run_async

console = Console()


def _contains_only_task_version_not_found(exc: BaseException) -> bool:
    from harbor.registry.errors import TaskVersionNotFoundError

    pending = [exc]
    while pending:
        child = pending.pop()
        if isinstance(child, BaseExceptionGroup):
            pending.extend(child.exceptions)
        elif not isinstance(child, TaskVersionNotFoundError):
            return False
    return True


def _validate_token(value: str | None, label: str) -> None:
    if value is not None and (
        not value or any(char.isspace() or category(char) == "Cc" for char in value)
    ):
        console.print(
            f"[red]Error: {label} must be non-empty and contain no whitespace "
            "or control characters.[/red]"
        )
        raise typer.Exit(1)


def _validate_output_dir(output_dir: Path | None) -> None:
    if output_dir is None:
        return
    try:
        try:
            if S_ISDIR(output_dir.stat().st_mode):
                return
        except FileNotFoundError:
            if not output_dir.is_symlink():
                return
    except (OSError, ValueError):
        pass
    console.print("[red]Error: --output-dir must be a directory.[/red]")
    raise typer.Exit(1)


def _validate_download_inputs(
    name: str,
    ref: str | None,
    output_dir: Path | None,
    registry_url: str | None = None,
    repo: str | None = None,
) -> None:
    _validate_token(name, "Name")
    if (
        name.startswith("/")
        or name.endswith("/")
        or "//" in name
        or (repo is None and name.count("/") > 1)
    ):
        console.print("[red]Error: Name must be in 'name' or 'org/name' format.[/red]")
        raise typer.Exit(1)
    _validate_token(ref, "Ref")
    _validate_token(registry_url, "--registry-url")
    _validate_token(repo, "--repo")
    _validate_output_dir(output_dir)


def _resolve_export_mode(export: bool, cache: bool) -> bool | None:
    """Resolve --export / --cache flags into the export parameter.

    Returns True (export), False (cache), or None (auto-detect).
    """
    if export and cache:
        console.print("[red]Error: Cannot specify both --export and --cache[/red]")
        raise typer.Exit(1)
    if export:
        return True
    if cache:
        return False
    return None


async def _download_task(
    name: str,
    ref: str,
    overwrite: bool,
    output_dir: Path | None,
    export: bool = False,
) -> None:
    """Download a single task by package reference."""
    _validate_download_inputs(name, ref, output_dir)
    from harbor.registry.errors import TaskVersionNotFoundError
    from harbor.models.task.id import PackageTaskId
    from harbor.tasks.client import TaskClient

    org, short_name = name.split("/", 1)

    task_id = PackageTaskId(
        org=org,
        name=short_name,
        ref=ref,
    )

    display_ref = escape(f"{name}@{ref}")
    console.print(f"[cyan]Downloading task: {display_ref}[/cyan]")

    task_client = TaskClient()
    try:
        with console.status("[bold green]Downloading task..."):
            result = await task_client.download_tasks(
                task_ids=[task_id],
                overwrite=overwrite,
                output_dir=output_dir,
                export=export,
            )
    except (TaskVersionNotFoundError, ExceptionGroup) as exc:
        if isinstance(exc, ExceptionGroup) and not (
            _contains_only_task_version_not_found(exc)
        ):
            raise
        console.print(
            f"[red]Error: Task '{display_ref}' was not found or you do not "
            "have access.[/red]"
        )
        raise typer.Exit(1) from None

    console.print(
        f"\n[green]Successfully downloaded {len(result.paths)} task(s)[/green]"
    )


async def _download_dataset(
    name: str,
    version: str | None,
    overwrite: bool,
    output_dir: Path | None,
    registry_url: str | None,
    registry_path: Path | None,
    export: bool = False,
    repo: str | None = None,
) -> None:
    """Download a dataset (registry, package, or git repo)."""
    _validate_download_inputs(name, version, output_dir, registry_url, repo)
    from rich.live import Live
    from rich.progress import (
        BarColumn,
        MofNCompleteColumn,
        Progress,
        SpinnerColumn,
        TextColumn,
        TimeElapsedColumn,
        TimeRemainingColumn,
    )

    from harbor.registry.client.base import BaseRegistryClient
    from harbor.tasks.client import TaskDownloadResult, TaskIdType

    # In export mode, create a dataset-name wrapper directory (like git clone).
    # Resolve export=None here so we know the effective mode.
    effective_export = export if export is not None else True
    if effective_export and output_dir is not None:
        dataset_name = name.split("/")[-1]
        output_dir = output_dir / dataset_name
        _validate_output_dir(output_dir)

    client: BaseRegistryClient

    if repo is not None:
        from harbor.registry.client.factory import RegistryClientFactory

        if registry_url is not None:
            console.print(
                "[red]Error: --repo and --registry-url are mutually exclusive[/red]"
            )
            raise typer.Exit(1)

        console.print(f"[blue]Using git repo registry: {escape(repo)}[/blue]")
        client = RegistryClientFactory.create(repo=repo, registry_path=registry_path)
        dataset_ref = f"{name}@{version}" if version else name
    elif "/" in name:
        from harbor.registry.client.package import PackageDatasetClient

        client = PackageDatasetClient()
        dataset_ref = f"{name}@{version or 'latest'}"
    else:
        from harbor.registry.client.factory import RegistryClientFactory

        if registry_url is not None and registry_path is not None:
            console.print(
                "[red]Error: Cannot specify both --registry-url and --registry-path[/red]"
            )
            raise typer.Exit(1)

        if registry_path is not None:
            console.print(
                f"[blue]Using local registry: {escape(str(registry_path))}[/blue]"
            )
        elif registry_url is not None:
            console.print(f"[blue]Using remote registry: {escape(registry_url)}[/blue]")

        client = RegistryClientFactory.create(
            registry_url=registry_url, registry_path=registry_path
        )
        dataset_ref = f"{name}@{version}" if version else name

    display_ref = escape(f"{name}@{version or 'latest'}")
    console.print(f"[cyan]Downloading dataset: {display_ref}[/cyan]")

    progress = Progress(
        SpinnerColumn(),
        MofNCompleteColumn(),
        TextColumn("[progress.description]{task.description}"),
        BarColumn(),
        TimeElapsedColumn(),
        TimeRemainingColumn(),
    )

    def on_total_known(total: int) -> None:
        progress.update(progress_task, total=total)

    def on_complete(task_id: TaskIdType, _result: TaskDownloadResult) -> None:
        progress.advance(progress_task)

    try:
        with Live(progress, console=console, refresh_per_second=10):
            progress_task = progress.add_task("Downloading tasks...", total=None)
            items = await client.download_dataset(
                dataset_ref,
                overwrite=overwrite,
                output_dir=output_dir,
                export=export,
                on_task_download_complete=on_complete,
                on_total_known=on_total_known,
            )
    except DATASET_RESOLUTION_ERRORS as exc:
        console.print(
            f"[red]Error: {escape(str(exc))}. No files were downloaded.[/red]"
        )
        raise typer.Exit(1) from None
    except (KeyError, ValueError):
        console.print(
            f"[red]Error: Dataset '{escape(name)}' (version: "
            f"'{escape(str(version))}') not found[/red]"
        )
        raise typer.Exit(1)

    console.print(f"\n[green]Successfully downloaded {len(items)} task(s)[/green]")


def download_command(
    name: Annotated[
        str,
        typer.Argument(
            help="Name of a task or dataset to download. "
            "Use 'org/name@ref' for registry tasks/datasets, or 'name@version' for legacy registry datasets."
        ),
    ],
    output_dir: Annotated[
        Path | None,
        typer.Option(
            "-o",
            "--output-dir",
            help="Directory to download to. Defaults to current directory in export mode, or ~/.cache/harbor/tasks in cache mode.",
            show_default=False,
        ),
    ] = None,
    overwrite: Annotated[
        bool,
        typer.Option(
            "--overwrite",
            help="Overwrite existing tasks.",
        ),
    ] = False,
    registry_url: Annotated[
        str | None,
        typer.Option(
            "--registry-url",
            help="Legacy registry.json URL.",
            show_default="The default legacy harbor registry.",
        ),
    ] = None,
    registry_path: Annotated[
        Path | None,
        typer.Option(
            "--registry-path",
            help="Path to a registry.json file or its parent directory. With --repo, this is a repo-relative path.",
            show_default=False,
        ),
    ] = None,
    repo: Annotated[
        str | None,
        typer.Option(
            "--repo",
            help="Git registry to resolve the dataset from (e.g. 'org/name' or a full git URL, optionally pinned with '@ref').",
            show_default=False,
        ),
    ] = None,
    export: Annotated[
        bool,
        typer.Option(
            "--export",
            help="Export mode (default): <output-dir>/<dataset-name>/<task-name>/. Defaults output dir to current directory.",
        ),
    ] = False,
    cache: Annotated[
        bool,
        typer.Option(
            "--cache",
            help="Cache mode: content-addressable layout under ~/.cache/harbor/tasks.",
        ),
    ] = False,
) -> None:
    """Download a task or dataset.

    Auto-detects whether the argument is a task or dataset.

    There are two download modes:

    Export mode (default): Downloads to a human-readable layout. Datasets produce
    <output-dir>/<dataset-name>/<task-name>/, and single tasks produce
    <output-dir>/<task-name>/. Defaults output dir to the current directory.

    Cache mode (with --cache): Downloads to ~/.cache/harbor/tasks with a
    content-addressable layout (<org>/<name>/<digest>/). Tasks are deduplicated
    across datasets.

    Use --export or --cache to override the default behavior.

    Examples:
        harbor download my-dataset@v1.0
        harbor download org/my-task@latest
        harbor download org/my-dataset@latest -o ./datasets
        harbor download org/my-dataset@latest --cache
    """
    export_mode = _resolve_export_mode(export, cache)

    # Default to export mode
    if export_mode is None:
        export_mode = True

    # In export mode, default output dir to current directory
    if export_mode and output_dir is None:
        output_dir = Path(".")

    # Parse name@ref
    if "@" in name:
        bare_name, ref = name.split("@", 1)
    else:
        bare_name = name
        ref = None

    _validate_download_inputs(bare_name, ref, output_dir, registry_url, repo)
    if repo is not None and "/" in bare_name:
        console.print(
            "[red]Error: dataset name with --repo must be a bare name (no '/')[/red]"
        )
        raise typer.Exit(1)

    # Keep storage authentication and downloads on the same event loop.
    async def _dispatch() -> None:
        if repo is not None or "/" not in bare_name:
            await _download_dataset(
                name=bare_name,
                version=ref,
                overwrite=overwrite,
                output_dir=output_dir,
                registry_url=registry_url,
                registry_path=registry_path,
                export=export_mode,
                repo=repo,
            )
            return

        # Resolve a qualified package name through the registry API
        from harbor.api.client import create_client
        from harbor_client.errors import ApiError

        org, short_name = bare_name.split("/", 1)

        try:
            package_metadata = await create_client().packages.get(
                organization_name=org, name=short_name
            )
        except ApiError as exc:
            if exc.status_code != 404:
                raise
            package_metadata = None
        pkg_type = package_metadata.type if package_metadata is not None else None

        if pkg_type is None:
            console.print(
                f"[red]Error: Package '{escape(bare_name)}' was not found or you do not "
                "have access.[/red]"
            )
            raise typer.Exit(1)

        if pkg_type == "task":
            await _download_task(
                name=bare_name,
                ref=ref or "latest",
                overwrite=overwrite,
                output_dir=output_dir,
                export=export_mode,
            )
        elif pkg_type == "dataset":
            await _download_dataset(
                name=bare_name,
                version=ref or "latest",
                overwrite=overwrite,
                output_dir=output_dir,
                registry_url=registry_url,
                registry_path=registry_path,
                export=export_mode,
            )
        else:
            console.print(
                f"[red]Error: Unknown package type '{escape(str(pkg_type))}' "
                f"for '{escape(bare_name)}'[/red]"
            )
            raise typer.Exit(1)

    run_async(_dispatch())
