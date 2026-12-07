import os
from io import StringIO
from unittest.mock import AsyncMock, MagicMock

import pytest
from rich.console import Console
from rich.text import Text
from typer import Typer
from typer.testing import CliRunner

from harbor.cli.publish import (
    _humanize_bytes,
    _publish_datasets,
    _resolve_paths,
    publish_command,
)
from harbor.publisher.publisher import (
    BatchPublishResult,
    DatasetPublishResult,
    PublishResult,
)


@pytest.fixture(autouse=True)
def _isolated_credentials(monkeypatch, tmp_path) -> None:
    monkeypatch.delenv("HARBOR_API_KEY", raising=False)
    monkeypatch.setattr(
        "harbor.auth.credentials.CREDENTIALS_PATH", tmp_path / "credentials.json"
    )


class TestResolvePaths:
    def test_single_task_dir(self, tmp_path):
        task_dir = tmp_path / "my-task"
        task_dir.mkdir()
        (task_dir / "task.toml").write_text("[task]\nname = 'my-task'\n")

        task_dirs, dataset_dirs, _, _ = _resolve_paths([task_dir])
        assert task_dirs == [task_dir.resolve()]
        assert dataset_dirs == []

    def test_folder_of_tasks(self, tmp_path):
        for name in ["task-a", "task-b", "task-c"]:
            d = tmp_path / name
            d.mkdir()
            (d / "task.toml").write_text(f"[task]\nname = '{name}'\n")

        # Also create a non-task directory
        (tmp_path / "not-a-task").mkdir()

        task_dirs, dataset_dirs, _, _ = _resolve_paths([tmp_path])
        assert len(task_dirs) == 3
        assert all((r / "task.toml").exists() for r in task_dirs)
        assert dataset_dirs == []

    def test_mixed_paths(self, tmp_path):
        # A direct task dir
        single = tmp_path / "single-task"
        single.mkdir()
        (single / "task.toml").write_text("[task]\nname = 'single'\n")

        # A folder containing tasks
        folder = tmp_path / "folder"
        folder.mkdir()
        for name in ["sub-a", "sub-b"]:
            d = folder / name
            d.mkdir()
            (d / "task.toml").write_text(f"[task]\nname = '{name}'\n")

        task_dirs, dataset_dirs, _, _ = _resolve_paths([single, folder])
        assert len(task_dirs) == 3
        assert dataset_dirs == []

    def test_empty_folder(self, tmp_path):
        empty = tmp_path / "empty"
        empty.mkdir()
        task_dirs, dataset_dirs, _, _ = _resolve_paths([empty])
        assert task_dirs == []
        assert dataset_dirs == []

    def test_nonexistent_path(self, tmp_path, capsys):
        fake = tmp_path / "nope.txt"
        fake.write_text("not a dir")
        task_dirs, dataset_dirs, _, _ = _resolve_paths([fake])
        assert task_dirs == []
        assert dataset_dirs == []
        captured = capsys.readouterr()
        assert "Warning" in captured.out

    def test_skips_non_task_subdirs(self, tmp_path):
        (tmp_path / "has-toml").mkdir()
        (tmp_path / "has-toml" / "task.toml").write_text("[task]\nname = 't'\n")
        (tmp_path / "no-toml").mkdir()
        (tmp_path / "no-toml" / "readme.md").write_text("hi")

        task_dirs, dataset_dirs, _, _ = _resolve_paths([tmp_path])
        assert len(task_dirs) == 1
        assert dataset_dirs == []


class TestHumanizeBytes:
    @pytest.mark.parametrize(
        ("value", "expected"),
        [
            (0, "0 B"),
            (512, "512 B"),
            (1024, "1.0 KB"),
            (1536, "1.5 KB"),
            (1048576, "1.0 MB"),
            (1073741824, "1.0 GB"),
        ],
    )
    def test_humanize(self, value, expected):
        assert _humanize_bytes(value) == expected


@pytest.mark.asyncio
async def test_public_dataset_publish_prompt_describes_access_semantics(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path,
) -> None:
    dataset_dir = tmp_path / "demo-dataset"
    dataset_dir.mkdir()
    monkeypatch.setattr("harbor.cli.sync.sync_dataset", MagicMock(return_value=[]))
    publisher = MagicMock()
    publisher.publish_dataset = AsyncMock(
        return_value=DatasetPublishResult(
            name="acme/demo-dataset",
            content_hash="a" * 64,
            revision=1,
            task_count=2,
            file_count=1,
        )
    )
    console = MagicMock()
    console.input.return_value = "y"

    await _publish_datasets(
        publisher,
        console,
        [dataset_dir],
        tags={"latest"},
        visibility="public",
    )

    prompt = console.input.call_args.args[0]
    assert "sets visibility only for a new package" in prompt
    assert "new or already public" in prompt
    assert "referenced task packages owned by its organization" in prompt
    assert "third-party task access is unchanged" in prompt
    assert "all its tasks public" not in prompt
    publisher.publish_dataset.assert_awaited_once_with(
        dataset_dir,
        tags={"latest"},
        visibility="public",
        promote_tasks=True,
    )


@pytest.mark.asyncio
async def test_declining_public_dataset_prompt_skips_publish(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path,
) -> None:
    dataset_dir = tmp_path / "demo-dataset"
    dataset_dir.mkdir()
    monkeypatch.setattr("harbor.cli.sync.sync_dataset", MagicMock(return_value=[]))
    publisher = MagicMock()
    publisher.publish_dataset = AsyncMock()
    console = MagicMock()
    console.input.return_value = "n"

    await _publish_datasets(
        publisher,
        console,
        [dataset_dir],
        tags=None,
        visibility="public",
    )

    publisher.publish_dataset.assert_not_awaited()


@pytest.mark.parametrize("skipped", [False, True])
@pytest.mark.parametrize("kind", ["task", "dataset"])
def test_publish_share(monkeypatch, tmp_path, kind, skipped):
    from typer import Typer
    from typer.testing import CliRunner

    from harbor.cli.publish import publish_command
    from harbor.publisher.publisher import BatchPublishResult, PublishResult

    package_dir = tmp_path / "package"
    package_dir.mkdir()
    (package_dir / f"{kind}.toml").touch()
    if kind == "dataset":
        child = package_dir / "child"
        child.mkdir()
        (child / "task.toml").touch()
    publisher = MagicMock()
    credential_check = MagicMock()
    monkeypatch.setattr("harbor.api.client.require_api_credential", credential_check)
    publisher.publish_dataset = AsyncMock(
        return_value=DatasetPublishResult(
            name="example/package",
            content_hash="a" * 64,
            revision=1,
            task_count=1,
            file_count=1,
            skipped=skipped,
        )
    )

    async def publish_tasks(task_dirs, **kwargs):
        result = PublishResult(
            name="example/package" if kind == "task" else "example/child",
            content_hash="a" * 64,
            archive_path="package.tar.gz",
            file_count=1,
            archive_size_bytes=1,
            build_time_sec=0,
            upload_time_sec=0,
            skipped=skipped,
            db_skipped=skipped,
        )
        for task_dir in task_dirs:
            kwargs["on_task_upload_start"](task_dir)
            kwargs["on_task_upload_complete"](task_dir, result)
        return BatchPublishResult(results=[result], total_time_sec=0)

    publisher.publish_tasks = AsyncMock(side_effect=publish_tasks)
    monkeypatch.setattr("harbor.cli.publish.Publisher", lambda: publisher)
    monkeypatch.setattr("harbor.cli.sync.sync_dataset", lambda _: [])
    grant = AsyncMock()
    monkeypatch.setattr("harbor.cli.package_access._grant", grant)
    app = Typer()
    app.command()(publish_command)
    result = CliRunner().invoke(
        app, [str(package_dir), "--share", "team-a", "--share", "team-b", "--yes"]
    )
    assert result.exit_code == 0, result.exception
    credential_check.assert_called_once_with()
    grant.assert_awaited_once_with(
        "example/package",
        kind,
        ["team-a", "team-b"],
        dry_run=False,
        yes=True,
        as_json=False,
    )


@pytest.mark.parametrize("failure", [None, "publish", "share"])
def test_publish_sharing_failures_and_default(monkeypatch, tmp_path, failure):
    from typer import Typer
    from typer.testing import CliRunner

    from harbor.cli.publish import publish_command

    (tmp_path / "dataset.toml").touch()
    publisher = MagicMock()
    credential_check = MagicMock()
    monkeypatch.setattr("harbor.api.client.require_api_credential", credential_check)
    publisher.publish_dataset = AsyncMock(
        return_value=DatasetPublishResult(
            name="example/package",
            content_hash="a" * 64,
            revision=1,
            task_count=0,
            file_count=1,
        ),
        side_effect=RuntimeError("publish failed") if failure == "publish" else None,
    )
    monkeypatch.setattr("harbor.cli.publish.Publisher", lambda: publisher)
    monkeypatch.setattr("harbor.cli.sync.sync_dataset", lambda _: [])
    grant = AsyncMock(
        side_effect=RuntimeError("share failed") if failure == "share" else None
    )
    monkeypatch.setattr("harbor.cli.package_access._grant", grant)
    app = Typer()
    app.command()(publish_command)
    args = [str(tmp_path)] + (["--share", "team-a"] if failure else [])
    result = CliRunner().invoke(app, args)
    assert result.exit_code == (1 if failure else 0)
    credential_check.assert_called_once_with()
    if failure == "share":
        grant.assert_awaited_once_with(
            "example/package",
            "dataset",
            ["team-a"],
            dry_run=False,
            yes=False,
            as_json=False,
        )
    else:
        grant.assert_not_awaited()


@pytest.mark.parametrize("kind", ["task", "dataset"])
def test_publish_requires_local_credential(monkeypatch, tmp_path, kind):
    from typer import Typer
    from typer.testing import CliRunner

    from harbor.cli.publish import publish_command

    (tmp_path / f"{kind}.toml").touch()
    publisher = MagicMock(publish_tasks=AsyncMock(), publish_dataset=AsyncMock())
    monkeypatch.setattr("harbor.cli.publish.Publisher", lambda: publisher)
    grant = AsyncMock()
    monkeypatch.setattr("harbor.cli.package_access._grant", grant)
    app = Typer()
    app.command()(publish_command)

    result = CliRunner().invoke(app, [str(tmp_path), "--share", "team-a"])

    assert result.exit_code == 1
    publisher.publish_tasks.assert_not_awaited()
    publisher.publish_dataset.assert_not_awaited()
    grant.assert_not_awaited()


@pytest.fixture
def publish_stubs(monkeypatch):
    app = Typer()
    app.command()(publish_command)
    publisher = MagicMock(
        publish_tasks=AsyncMock(
            return_value=BatchPublishResult(results=[], total_time_sec=0)
        ),
        publish_dataset=AsyncMock(
            return_value=DatasetPublishResult(
                name="example/dataset",
                content_hash="a" * 64,
                revision=1,
                task_count=0,
                file_count=1,
            )
        ),
    )
    factory = MagicMock(return_value=publisher)
    sync = MagicMock(return_value=[])
    grant = AsyncMock()
    monkeypatch.setattr("harbor.cli.publish.Publisher", factory)
    monkeypatch.setattr("harbor.api.client.require_api_credential", MagicMock())
    monkeypatch.setattr("harbor.cli.sync.sync_dataset", sync)
    monkeypatch.setattr("harbor.cli.package_access._grant", grant)
    return app, publisher, factory, sync, grant


@pytest.mark.parametrize("option", ["--tag", "--share"])
@pytest.mark.parametrize(
    "value", ["", "  ", "bad\0value", "bad\nvalue", "bad\x7fvalue"]
)
def test_publish_rejects_invalid_repeatable_option(
    tmp_path, publish_stubs, option, value
):
    app, _, factory, sync, grant = publish_stubs
    (tmp_path / "dataset.toml").touch()
    result = CliRunner().invoke(app, [str(tmp_path), option, "valid", option, value])
    assert result.exit_code == 1
    factory.assert_not_called()
    sync.assert_not_called()
    grant.assert_not_awaited()


@pytest.mark.parametrize("option", ["--org", "--share-user"])
@pytest.mark.parametrize("value", ["example", "", "  ", "bad\0value", "bad\x7fvalue"])
def test_publish_rejects_unsupported_access_options(
    tmp_path, publish_stubs, option, value
):
    app, _, factory, sync, grant = publish_stubs
    (tmp_path / "dataset.toml").touch()
    result = CliRunner().invoke(app, [str(tmp_path), option, value])
    assert result.exit_code == 2
    factory.assert_not_called()
    sync.assert_not_called()
    grant.assert_not_awaited()


@pytest.mark.parametrize("value", ["0", "-1"])
def test_publish_rejects_nonpositive_concurrency(tmp_path, publish_stubs, value):
    app, _, factory, _, _ = publish_stubs
    (tmp_path / "task.toml").touch()
    result = CliRunner().invoke(app, [str(tmp_path), "--concurrency", value])
    assert result.exit_code == 1
    factory.assert_not_called()


@pytest.mark.parametrize("value", [False, True])
def test_publish_rejects_boolean_concurrency(tmp_path, publish_stubs, value):
    _, _, factory, _, _ = publish_stubs
    (tmp_path / "task.toml").touch()
    with pytest.raises(SystemExit) as exc:
        publish_command(paths=[tmp_path], concurrency=value)
    assert exc.value.code == 1
    factory.assert_not_called()


@pytest.mark.parametrize("mixed", [False, True])
@pytest.mark.parametrize("kind", ["missing", "fifo", "file", "manifest_fifo"])
def test_publish_rejects_invalid_explicit_targets(tmp_path, publish_stubs, mixed, kind):
    app, _, factory, sync, grant = publish_stubs
    valid = tmp_path / "valid"
    valid.mkdir()
    (valid / "task.toml").touch()
    target = tmp_path / ("dataset.toml" if kind == "manifest_fifo" else "other")
    if kind in ("fifo", "manifest_fifo"):
        if not hasattr(os, "mkfifo"):
            pytest.skip("FIFOs are not supported")
        os.mkfifo(target)
    elif kind == "file":
        target.touch()
    args = [str(valid), str(target)] if mixed else [str(target)]
    result = CliRunner().invoke(app, args)
    assert result.exit_code == 1
    factory.assert_not_called()
    sync.assert_not_called()
    grant.assert_not_awaited()


@pytest.mark.parametrize("kind", ["fifo", "directory"])
@pytest.mark.parametrize(
    ("marker_name", "mode"),
    [
        ("dataset.toml", "direct"),
        ("task.toml", "direct"),
        ("task.toml", "folder"),
        ("task.toml", "dataset"),
        ("task.toml", "dataset_no_tasks"),
        ("task.toml", "manifest"),
    ],
)
def test_publish_rejects_nonregular_markers_before_all_work(
    tmp_path, publish_stubs, kind, marker_name, mode
):
    app, _, factory, sync, grant = publish_stubs
    valid = tmp_path / "valid"
    valid.mkdir()
    (valid / "task.toml").touch()
    root = tmp_path / "target"
    root.mkdir()
    child = root
    if mode != "direct":
        child = root / "child"
        child.mkdir()
    if mode in ("dataset", "dataset_no_tasks", "manifest"):
        (root / "dataset.toml").touch()
    marker = child / marker_name
    if kind == "fifo":
        if not hasattr(os, "mkfifo"):
            pytest.skip("FIFOs are not supported")
        os.mkfifo(marker)
    else:
        marker.mkdir()
    target = root / "dataset.toml" if mode == "manifest" else root
    args = [str(valid), str(target)]
    if mode == "dataset_no_tasks":
        args.append("--no-tasks")
    result = CliRunner().invoke(app, args)
    assert result.exit_code == 1
    factory.assert_not_called()
    sync.assert_not_called()
    grant.assert_not_awaited()


def test_publish_accepts_minimum_concurrency_and_tags(tmp_path, publish_stubs):
    app, publisher, _, _, _ = publish_stubs
    (tmp_path / "task.toml").touch()
    result = CliRunner().invoke(
        app, [str(tmp_path), "-c", "1", "--tag", "release", "-t", "v1"]
    )
    assert result.exit_code == 0, result.exception
    publisher.publish_tasks.assert_awaited_once()
    assert publisher.publish_tasks.call_args.args[0] == [tmp_path.resolve()]
    assert publisher.publish_tasks.call_args.kwargs["max_concurrency"] == 1
    assert publisher.publish_tasks.call_args.kwargs["tags"] == {"release", "v1"}


@pytest.mark.parametrize("mode", ["directory", "directory_no_tasks", "manifest"])
def test_publish_accepts_dataset_paths_and_preserves_task_discovery(
    tmp_path, publish_stubs, mode
):
    app, publisher, _, sync, _ = publish_stubs
    manifest = tmp_path / "dataset.toml"
    manifest.touch()
    child = tmp_path / "child"
    child.mkdir()
    (child / "task.toml").touch()
    args = [str(manifest if mode == "manifest" else tmp_path)]
    if mode == "directory_no_tasks":
        args.append("--no-tasks")
    result = CliRunner().invoke(app, args)
    assert result.exit_code == 0, result.exception
    sync.assert_called_once_with(tmp_path.resolve())
    publisher.publish_dataset.assert_awaited_once_with(
        tmp_path.resolve(), tags=None, visibility="private", promote_tasks=False
    )
    if mode == "directory":
        publisher.publish_tasks.assert_awaited_once()
        assert publisher.publish_tasks.call_args.args[0] == [child.resolve()]
    else:
        publisher.publish_tasks.assert_not_awaited()


@pytest.mark.parametrize("kind", ["task", "dataset"])
def test_publish_handles_rich_markup_in_result_names(tmp_path, publish_stubs, kind):
    app, publisher, _, _, _ = publish_stubs
    (tmp_path / f"{kind}.toml").touch()
    publisher.publish_tasks.return_value = BatchPublishResult(
        results=[
            PublishResult(
                name="example/[/red]",
                content_hash="[/red]",
                archive_path="package.tar.gz",
                file_count=1,
                archive_size_bytes=1,
                build_time_sec=0,
                upload_time_sec=0,
            )
        ],
        total_time_sec=0,
    )
    publisher.publish_dataset.return_value = DatasetPublishResult(
        name="example/[/red]",
        content_hash="[/red]",
        revision=1,
        task_count=0,
        file_count=1,
    )
    result = CliRunner().invoke(app, [str(tmp_path)])
    assert result.exit_code == 0, result.exception


@pytest.mark.asyncio
async def test_public_dataset_prompt_preserves_literal_path_name(
    tmp_path, publish_stubs
):
    _, publisher, _, _, _ = publish_stubs
    dataset_dir = tmp_path / "[bold]dataset"
    dataset_dir.mkdir()
    console = MagicMock()

    def confirm(prompt):
        assert dataset_dir.name in Text.from_markup(prompt).plain
        return "y"

    console.input.side_effect = confirm
    await _publish_datasets(publisher, console, [dataset_dir], None, "public")
    publisher.publish_dataset.assert_awaited_once_with(
        dataset_dir, tags=None, visibility="public", promote_tasks=True
    )


@pytest.mark.asyncio
async def test_dataset_api_error_with_markup_preserves_failure_exit(
    tmp_path, monkeypatch, publish_stubs
):
    _, publisher, _, _, _ = publish_stubs
    monkeypatch.setattr("harbor.api.client.HarborAPIError", RuntimeError)
    monkeypatch.setattr(
        "harbor.api.client.api_error_message", lambda _: "API returned [/blue]"
    )
    publisher.publish_dataset.side_effect = RuntimeError("request failed")
    with pytest.raises(SystemExit) as exc:
        await _publish_datasets(
            publisher, Console(file=StringIO()), [tmp_path], None, "private"
        )
    assert exc.value.code == 1
