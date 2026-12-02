import os
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest
import typer
from typer.testing import CliRunner

from harbor.cli.main import app
from harbor.models.dataset.manifest import DatasetManifest
from harbor.registry.client.base import EmptyDatasetError


def _manifest_text(*names: str) -> str:
    tasks = "".join(
        f'\n[[tasks]]\nname = "{name}"\ndigest = "sha256:{"a" * 64}"\n'
        for name in names
    )
    return '# dataset header\n[dataset]\nname = "org/dataset"\n' + tasks


@pytest.fixture
def target_manifest(tmp_path: Path) -> Path:
    target = tmp_path / "dataset.toml"
    target.write_text(
        _manifest_text("org/task", "org/other")
        + '\n[[files]]\npath = "metric.py"\n\n[metadata]\nsource = "local"\n'
    )
    return target


@pytest.mark.parametrize("invalid", ["", "   ", "org/task\x00", "org/task\n", "\x7f"])
@pytest.mark.parametrize("selector", ["package", "--from"])
def test_remove_rejects_invalid_selectors(
    target_manifest: Path, monkeypatch: pytest.MonkeyPatch, selector: str, invalid: str
) -> None:
    monkeypatch.chdir(target_manifest.parent)
    before = target_manifest.read_bytes()
    args = (
        [invalid, "--from", str(target_manifest)]
        if selector == "package"
        else ["org/task", "--from", invalid]
    )

    result = CliRunner().invoke(app, ["dataset", "remove", *args])

    assert result.exit_code == 2, result.exception
    assert target_manifest.read_bytes() == before


@pytest.mark.parametrize(
    "kind",
    [
        "missing",
        "malformed",
        "invalid-model",
        "invalid-utf8",
        "fifo",
        "directory",
        "directory-file",
        "unreadable",
    ],
)
@pytest.mark.parametrize("source", [False, True])
def test_remove_rejects_bad_manifests(
    target_manifest: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    kind: str,
    source: bool,
) -> None:
    before = target_manifest.read_bytes()
    bad = tmp_path / "bad" / "dataset.toml"
    bad.parent.mkdir()
    if kind == "malformed":
        bad.write_text("[dataset\n")
    elif kind == "invalid-model":
        bad.write_text("[metadata]\n")
    elif kind == "invalid-utf8":
        bad.write_bytes(b"\xff")
    elif kind == "fifo":
        if not hasattr(os, "mkfifo"):
            pytest.skip("FIFO creation is unavailable")
        os.mkfifo(bad)
        path_open = Path.open
        descriptor_open = os.open

        def reject_fifo_path_open(path, *args, **kwargs):
            if path == bad:
                pytest.fail("The command attempted a blocking open of a FIFO")
            return path_open(path, *args, **kwargs)

        def reject_blocking_descriptor_open(path, flags, *args, **kwargs):
            if path == bad and not flags & os.O_NONBLOCK:
                pytest.fail("The command attempted a blocking open of a FIFO")
            return descriptor_open(path, flags, *args, **kwargs)

        monkeypatch.setattr(Path, "open", reject_fifo_path_open)
        monkeypatch.setattr(os, "open", reject_blocking_descriptor_open)
    elif kind in ("directory", "directory-file"):
        bad.mkdir()
    elif kind == "unreadable":
        bad.write_text(_manifest_text("org/task"))
        original_open = os.open

        def deny_read(path, flags, *args, **kwargs):
            if path == bad:
                raise PermissionError("manifest cannot be read")
            return original_open(path, flags, *args, **kwargs)

        monkeypatch.setattr(os, "open", deny_read)

    if source:
        package = bad.parent if kind == "directory" else bad
        args = [str(package), "--from", str(target_manifest)]
    else:
        args = [
            "org/task",
            "--from",
            str(bad if kind == "directory-file" else bad.parent),
        ]

    with patch("harbor.api.client.create_client") as create_client:
        result = CliRunner().invoke(app, ["dataset", "remove", *args])

    assert result.exit_code == 1, result.exception
    assert isinstance(result.exception, SystemExit)
    create_client.assert_not_called()
    assert target_manifest.read_bytes() == before


@pytest.mark.parametrize(
    "selector", ["name", "task", "dataset-dir", "dataset-file", "scan"]
)
def test_remove_preserves_remaining_manifest(
    target_manifest: Path, tmp_path: Path, selector: str
) -> None:
    if selector == "name":
        package = "org/task"
    elif selector in ("dataset-dir", "dataset-file"):
        source = tmp_path / "source"
        source.mkdir()
        manifest = source / "dataset.toml"
        manifest.write_text(_manifest_text("org/task"))
        package = str(source if selector == "dataset-dir" else manifest)
    else:
        source = tmp_path / "source"
        source.mkdir()
        task = source / "task" if selector == "scan" else source
        task.mkdir(exist_ok=True)
        (task / "task.toml").write_text('[task]\nname = "org/task"\n')
        if selector == "scan":
            broken = source / "broken"
            broken.mkdir()
            (broken / "task.toml").write_text("[task\n")
        package = str(source)

    args = [package, "--from", str(target_manifest)]
    if selector == "scan":
        args.append("--scan")
    result = CliRunner().invoke(app, ["dataset", "remove", *args])

    assert result.exit_code == 0, result.exception
    manifest = DatasetManifest.from_toml_file(target_manifest)
    assert [task.name for task in manifest.tasks] == ["org/other"]
    assert [file.path for file in manifest.files] == ["metric.py"]
    assert manifest.metadata == {"source": "local"}
    assert target_manifest.read_text().startswith("# dataset header\n")


@pytest.mark.parametrize("scan", [False, True])
def test_remove_does_not_follow_escaping_task_config(
    target_manifest: Path, tmp_path: Path, scan: bool
) -> None:
    before = target_manifest.read_bytes()
    outside = tmp_path / "external.toml"
    outside.write_text('[task]\nname = "org/task"\n')
    source = tmp_path / "source"
    task = source / "task"
    task.mkdir(parents=True)
    try:
        (task / "task.toml").symlink_to(outside)
    except OSError:
        pytest.skip("Symlink creation is unavailable")

    args = [str(source if scan else task), "--from", str(target_manifest)]
    if scan:
        args.append("--scan")
    result = CliRunner().invoke(app, ["dataset", "remove", *args])

    assert result.exit_code == (0 if scan else 1), result.exception
    assert target_manifest.read_bytes() == before


def test_remove_write_failure_does_not_report_success(
    target_manifest: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    before = target_manifest.read_bytes()
    original_open = os.open

    def deny_write(path, flags, *args, **kwargs):
        if path == target_manifest and flags & os.O_WRONLY:
            raise PermissionError("cannot write manifest")
        return original_open(path, flags, *args, **kwargs)

    monkeypatch.setattr(os, "open", deny_write)
    with patch("harbor.cli.remove.console.print") as report:
        result = CliRunner().invoke(
            app, ["dataset", "remove", "org/task", "--from", str(target_manifest)]
        )

    assert result.exit_code == 1, result.exception
    assert isinstance(result.exception, SystemExit)
    assert not any("Removed" in str(call.args[0]) for call in report.call_args_list)
    assert target_manifest.read_bytes() == before


@pytest.mark.parametrize(
    ("error", "code"), [(EmptyDatasetError("org/[/bad]"), 1), (typer.Exit(7), 7)]
)
def test_remove_resolution_errors_are_clean(
    target_manifest: Path, error: Exception, code: int
) -> None:
    before = target_manifest.read_bytes()
    with patch(
        "harbor.cli.remove._collect_task_names_to_remove",
        new=AsyncMock(side_effect=error),
    ):
        result = CliRunner().invoke(
            app, ["dataset", "remove", "org/task", "--from", str(target_manifest)]
        )

    assert result.exit_code == code, result.exception
    assert isinstance(result.exception, SystemExit)
    assert target_manifest.read_bytes() == before
