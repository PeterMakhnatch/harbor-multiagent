import os
import sys
from io import StringIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
import typer
from rich.console import Console
from typer.testing import CliRunner

from harbor.cli import download
from harbor.cli.main import app
from harbor.registry.client.base import EmptyDatasetError, UnavailableDatasetTasksError
from harbor.registry.errors import TaskVersionNotFoundError

pytestmark = pytest.mark.unit
runner = CliRunner()


@pytest.fixture
def output(monkeypatch: pytest.MonkeyPatch) -> StringIO:
    stream = StringIO()
    monkeypatch.setattr(download, "console", Console(file=stream, width=200))
    return stream


@pytest.fixture
def clients(monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    api = MagicMock()
    api.packages.get = AsyncMock(return_value=None)
    api_factory = MagicMock(return_value=api)
    dataset = MagicMock()
    dataset.download_dataset = AsyncMock(return_value=[])
    registry_factory = MagicMock(return_value=dataset)
    package_dataset_factory = MagicMock(return_value=dataset)
    task = MagicMock()
    task.download_tasks = AsyncMock(return_value=SimpleNamespace(paths=[]))
    task_factory = MagicMock(return_value=task)
    monkeypatch.setattr("harbor.api.client.create_client", api_factory)
    monkeypatch.setattr(
        "harbor.registry.client.factory.RegistryClientFactory.create", registry_factory
    )
    monkeypatch.setattr(
        "harbor.registry.client.package.PackageDatasetClient", package_dataset_factory
    )
    monkeypatch.setattr("harbor.tasks.client.TaskClient", task_factory)
    return SimpleNamespace(
        api=api,
        api_factory=api_factory,
        dataset=dataset,
        registry_factory=registry_factory,
        package_dataset_factory=package_dataset_factory,
        task=task,
        task_factory=task_factory,
    )


def assert_no_clients(clients: SimpleNamespace) -> None:
    clients.api_factory.assert_not_called()
    clients.registry_factory.assert_not_called()
    clients.package_dataset_factory.assert_not_called()
    clients.task_factory.assert_not_called()


@pytest.mark.parametrize(
    "name",
    [
        "",
        " ",
        "@latest",
        "acme/task@",
        "/task",
        "acme/",
        "acme//task",
        "acme/task/extra",
        "acme /task",
        "acme/task name",
        "acme/task@ release",
        "acme/task@release\u00a0candidate",
        "acme/task@release\t",
        "acme/ta\x00sk",
        "acme/task@\x1btag",
        "acme/task@\x7ftag",
        "acme/task@\x85tag",
    ],
)
def test_invalid_name_or_ref_rejected_before_package_lookup(
    clients: SimpleNamespace, output: StringIO, name: str
) -> None:
    result = runner.invoke(app, ["download", name])
    assert result.exit_code == 1
    assert "Error:" in output.getvalue()
    assert_no_clients(clients)


@pytest.mark.parametrize("option", ["--registry-url", "--repo"])
@pytest.mark.parametrize("value", ["", "  ", "a b", "a\n", "a\x00b", "a\x1bb", "a\x7f"])
def test_invalid_registry_option_rejected_before_dispatch(
    clients: SimpleNamespace, output: StringIO, option: str, value: str
) -> None:
    result = runner.invoke(app, ["download", "dataset", option, value])
    assert result.exit_code == 1
    assert option in output.getvalue()
    assert_no_clients(clients)


@pytest.mark.parametrize(
    "args",
    [
        ["task", "download", "acme/task@"],
        ["task", "download", "acme/task\x00"],
        ["dataset", "download", "dataset@"],
        ["dataset", "download", "dataset", "--registry-url", "https://a b"],
        ["dataset", "download", "dataset", "--repo", "acme/repo\x7f"],
    ],
)
def test_dedicated_commands_share_validation(
    clients: SimpleNamespace, output: StringIO, args: list[str]
) -> None:
    result = runner.invoke(app, args)
    assert result.exit_code == 1
    assert "Error:" in output.getvalue()
    assert_no_clients(clients)


@pytest.mark.parametrize("kind", ["file", "fifo", "file-link", "dangling-link"])
def test_non_directory_output_rejected_before_dispatch(
    clients: SimpleNamespace, output: StringIO, tmp_path: Path, kind: str
) -> None:
    target = tmp_path / "output"
    if kind == "file":
        target.write_text("existing file")
    elif kind == "fifo":
        if not hasattr(os, "mkfifo"):
            pytest.skip("FIFOs are unavailable")
        os.mkfifo(target)
    elif kind == "file-link":
        file = tmp_path / "file"
        file.write_text("existing file")
        target.symlink_to(file)
    else:
        target.symlink_to(tmp_path / "absent")

    result = runner.invoke(app, ["download", "acme/task", "-o", str(target)])
    assert result.exit_code == 1
    assert "--output-dir must be a directory" in output.getvalue()
    assert_no_clients(clients)


@pytest.mark.parametrize(
    "command", [["task", "download", "acme/task"], ["dataset", "download", "dataset"]]
)
def test_dedicated_commands_reject_invalid_output(
    clients: SimpleNamespace, output: StringIO, tmp_path: Path, command: list[str]
) -> None:
    target = tmp_path / "output"
    target.write_text("existing file")
    result = runner.invoke(app, [*command, "-o", str(target)])
    assert result.exit_code == 1
    assert "--output-dir must be a directory" in output.getvalue()
    assert_no_clients(clients)


def test_dataset_export_rejects_existing_non_directory_wrapper(
    clients: SimpleNamespace, output: StringIO, tmp_path: Path
) -> None:
    target = tmp_path / "dataset"
    target.write_text("existing file")
    result = runner.invoke(app, ["download", "dataset", "-o", str(tmp_path)])
    assert result.exit_code == 1
    assert "--output-dir must be a directory" in output.getvalue()
    assert_no_clients(clients)


def test_dataset_export_preserves_missing_wrapper_and_slash_ref(
    clients: SimpleNamespace, output: StringIO, tmp_path: Path
) -> None:
    target = tmp_path / "output directory"
    result = runner.invoke(
        app,
        ["download", "dataset@release/v1", "--repo", "acme/repo@v1", "-o", str(target)],
    )
    assert result.exit_code == 0, result.exception
    clients.registry_factory.assert_called_once_with(
        repo="acme/repo@v1", registry_path=None
    )
    assert clients.dataset.download_dataset.await_args.args == ("dataset@release/v1",)
    assert (
        clients.dataset.download_dataset.await_args.kwargs["output_dir"]
        == target / "dataset"
    )


@pytest.mark.parametrize("kind", ["directory", "missing", "directory-link"])
def test_valid_output_path_and_digest_preserved(
    clients: SimpleNamespace, output: StringIO, tmp_path: Path, kind: str
) -> None:
    target = tmp_path / "output directory"
    if kind == "directory":
        target.mkdir()
    elif kind == "directory-link":
        directory = tmp_path / "directory"
        directory.mkdir()
        target.symlink_to(directory, target_is_directory=True)
    clients.api.packages.get.return_value = SimpleNamespace(type="task")

    result = runner.invoke(
        app, ["download", "acme/task@sha256:abc123", "--cache", "-o", str(target)]
    )
    assert result.exit_code == 0, result.exception
    clients.api.packages.get.assert_awaited_once_with(
        organization_name="acme", name="task"
    )
    call = clients.task.download_tasks.await_args.kwargs
    assert call["output_dir"] == target
    assert call["export"] is False
    assert call["task_ids"][0].ref == "sha256:abc123"


def _deep_group(mixed: bool) -> ExceptionGroup:
    leaves: list[Exception] = [TaskVersionNotFoundError("missing")]
    if mixed:
        leaves.append(RuntimeError("storage failed"))
    group = ExceptionGroup("download failed", leaves)
    for _ in range(sys.getrecursionlimit() + 10):
        group = ExceptionGroup("nested", [group])
    return group


@pytest.mark.parametrize("mixed", [False, True])
@pytest.mark.asyncio
async def test_deep_group_classification_and_handling(
    clients: SimpleNamespace, output: StringIO, mixed: bool
) -> None:
    group = _deep_group(mixed)
    clients.task.download_tasks.side_effect = group
    assert download._contains_only_task_version_not_found(group) is not mixed

    if mixed:
        with pytest.raises(ExceptionGroup) as caught:
            await download._download_task("acme/task", "latest", False, None)
        assert caught.value is group
        assert "was not found" not in output.getvalue()
    else:
        with pytest.raises(typer.Exit) as caught:
            await download._download_task("acme/task", "latest", False, None)
        assert caught.value.exit_code == 1
        assert "Task 'acme/task@latest' was not found" in output.getvalue()


def test_base_exception_group_with_non_exception_leaf_is_not_missing_only() -> None:
    group = BaseExceptionGroup(
        "failed", [TaskVersionNotFoundError("missing"), KeyboardInterrupt()]
    )
    assert not download._contains_only_task_version_not_found(group)


@pytest.mark.parametrize("package_type", [None, "[italic]unknown[/italic]"])
def test_package_error_preserves_literal_markup(
    clients: SimpleNamespace, output: StringIO, package_type: str | None
) -> None:
    clients.api.packages.get.return_value = (
        None if package_type is None else SimpleNamespace(type=package_type)
    )
    result = runner.invoke(app, ["download", "acme/[bold]task"])
    assert result.exit_code == 1
    if package_type is None:
        assert "Package 'acme/[bold]task' was not found" in output.getvalue()
    else:
        assert (
            "Unknown package type '[italic]unknown[/italic]' for 'acme/[bold]task'"
            in output.getvalue()
        )


@pytest.mark.asyncio
async def test_task_status_and_missing_error_preserve_literal_markup(
    clients: SimpleNamespace, output: StringIO
) -> None:
    clients.task.download_tasks.side_effect = TaskVersionNotFoundError("missing")
    with pytest.raises(typer.Exit) as caught:
        await download._download_task("acme/[bold]task", "[red]v[/red]", False, None)
    assert caught.value.exit_code == 1
    assert "Downloading task: acme/[bold]task@[red]v[/red]" in output.getvalue()
    assert "Task 'acme/[bold]task@[red]v[/red]' was not found" in output.getvalue()


@pytest.mark.parametrize(
    ("option", "value", "registry_label"),
    [
        ("--repo", "git@host:acme/repo[bold].git@v1", "git repo"),
        ("--registry-url", "https://host/registry[bold].json", "remote"),
        ("--registry-path", "registry[bold].json", "local"),
    ],
)
def test_dataset_status_and_not_found_preserve_literal_markup(
    clients: SimpleNamespace,
    output: StringIO,
    option: str,
    value: str,
    registry_label: str,
) -> None:
    clients.dataset.download_dataset.side_effect = ValueError("not found")
    result = runner.invoke(app, ["download", "[bold]data@[red]v[/red]", option, value])
    assert result.exit_code == 1
    assert f"Using {registry_label} registry: {value}" in output.getvalue()
    assert "Downloading dataset: [bold]data@[red]v[/red]" in output.getvalue()
    assert (
        "Dataset '[bold]data' (version: '[red]v[/red]') not found" in output.getvalue()
    )
    assert clients.dataset.download_dataset.await_args.args == (
        "[bold]data@[red]v[/red]",
    )


@pytest.mark.parametrize(
    "error",
    [
        EmptyDatasetError("[bold]data@v1"),
        UnavailableDatasetTasksError("[bold]data@v1", 2),
    ],
)
def test_dataset_resolution_error_preserves_literal_markup(
    clients: SimpleNamespace, output: StringIO, error: BaseException
) -> None:
    clients.dataset.download_dataset.side_effect = error
    result = runner.invoke(app, ["download", "dataset@v1"])
    assert result.exit_code == 1
    assert f"Error: {error}. No files were downloaded." in output.getvalue()
