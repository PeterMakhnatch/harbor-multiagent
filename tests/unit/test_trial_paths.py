"""Unit tests for TrialPaths helpers added for multi-step support."""

import os
from pathlib import Path

import pytest

from harbor.models.trial.paths import TrialPaths


@pytest.mark.unit
@pytest.mark.skipif(os.name != "nt", reason="requires Windows path semantics")
@pytest.mark.parametrize(
    "source", ["C:/logs/artifacts", r"c:\logs\artifacts", r"C:/logs\artifacts/"]
)
def test_windows_container_artifact_path_stays_on_host_drive(source: str) -> None:
    paths = TrialPaths(trial_dir=Path(r"D:\trial"))

    host_path = paths.host_artifact_path("main", source)

    assert host_path == Path(r"D:\trial\artifacts\C\logs\artifacts")
    assert host_path.is_relative_to(paths.artifacts_dir)
    assert host_path.drive == "D:"


@pytest.mark.unit
@pytest.mark.skipif(os.name == "nt", reason="requires POSIX path semantics")
@pytest.mark.parametrize(
    ("source", "drive"),
    [
        ("C:/logs/artifacts", "C:"),
        (r"c:\logs\artifacts", "c:"),
        (r"C:/logs\artifacts/", "C:"),
    ],
)
def test_windows_container_artifact_path_preserves_posix_host_layout(
    tmp_path: Path, source: str, drive: str
) -> None:
    paths = TrialPaths(trial_dir=tmp_path)

    host_path = paths.host_artifact_path("main", source)

    assert host_path == tmp_path / "artifacts" / drive / "logs" / "artifacts"


@pytest.mark.unit
@pytest.mark.parametrize(
    ("service", "source"),
    [
        ("main", "/var/log/v1..2/report.txt"),
        ("main", "var/log/v1..2/report.txt"),
        ("main", "var/log/v1..2/report.txt/"),
        ("api-server", "/var/log/v1..2/report.txt"),
        ("db.replica_1", "/var/log/v1..2/report.txt"),
    ],
)
def test_host_artifact_path_uses_flat_source_layout(
    tmp_path: Path, service: str, source: str
) -> None:
    paths = TrialPaths(trial_dir=tmp_path)
    assert paths.host_artifact_path(service, source) == (
        paths.artifacts_dir / "var" / "log" / "v1..2" / "report.txt"
    )


@pytest.mark.unit
@pytest.mark.parametrize(
    "service",
    ["", " ", ".", "..", "-db", "db/replica", r"db\replica", "db\n", "db\x85", "C:db"],
)
def test_host_artifact_path_rejects_invalid_services(
    tmp_path: Path, service: str
) -> None:
    paths = TrialPaths(trial_dir=tmp_path)
    with pytest.raises(ValueError, match="service"):
        paths.host_artifact_path(service, "/var/log/report.txt")


@pytest.mark.unit
@pytest.mark.parametrize(
    "source",
    [
        "",
        " ",
        ".",
        "/",
        "/./",
        "./var/log",
        "/var/./report.txt",
        "/var//report.txt",
        "/var/   /report.txt",
        "/var/report.txt//",
        "../escape.txt",
        "/var/../escape.txt",
        r"var\..\escape.txt",
        r"C:\var\..\escape.txt",
        "C:escape.txt",
        "var/C:/escape.txt",
        "/var/escape\x00.txt",
        "/var/escape\n.txt",
        "/var/escape\x85.txt",
        r"var\log\report.txt",
        r"C:\var\.\report.txt",
        r"C:\var\\report.txt",
        r"C:\var\   \report.txt",
        "//server/share/file",
        r"\\server\share\file",
        r"\escape.txt",
        r"var/\escape.txt",
    ],
)
def test_host_artifact_path_rejects_unsafe_sources(tmp_path: Path, source: str) -> None:
    paths = TrialPaths(trial_dir=tmp_path)
    with pytest.raises(ValueError, match="Artifact source|artifact source"):
        paths.host_artifact_path("main", source)


@pytest.mark.unit
@pytest.mark.skipif(os.name != "nt", reason="requires Windows path semantics")
@pytest.mark.parametrize("source", ["var/NUL.txt", "var/.. /file", "var/a:stream"])
def test_host_artifact_path_rejects_windows_path_aliases(
    tmp_path: Path, source: str
) -> None:
    with pytest.raises(ValueError, match="Invalid artifact source"):
        TrialPaths(tmp_path).host_artifact_path("main", source)


@pytest.mark.unit
@pytest.mark.parametrize(
    "component", ["artifacts", "artifacts/logs", "artifacts/logs/out.txt"]
)
@pytest.mark.parametrize("internal", [False, True])
def test_host_artifact_path_rejects_symlinked_ancestors_and_leaf(
    tmp_path: Path, component: str, internal: bool
) -> None:
    paths = TrialPaths(trial_dir=tmp_path / "trial")
    link = paths.trial_dir / component
    link.parent.mkdir(parents=True)
    target = (paths.trial_dir if internal else tmp_path) / "target"
    is_dir = not component.endswith(".txt")
    if is_dir:
        target.mkdir()
    else:
        target.touch()
    link.symlink_to(target, target_is_directory=is_dir)
    with pytest.raises(ValueError, match="Artifact output"):
        paths.host_artifact_path("main", "/logs/out.txt")


@pytest.mark.unit
@pytest.mark.parametrize("symlink_root", [False, True])
def test_output_helpers_keep_paths_under_symlinked_trial_location(
    tmp_path: Path, symlink_root: bool
) -> None:
    real = tmp_path / "real"
    real.mkdir()
    alias = tmp_path / "alias"
    alias.symlink_to(real, target_is_directory=True)
    trial_dir = alias if symlink_root else alias / "trial"
    paths = TrialPaths(trial_dir)

    artifact = paths.host_artifact_path("main", "/logs/out.txt")
    manifest = paths.step_artifacts_manifest_path("phase 1")
    assert artifact == trial_dir / "artifacts" / "logs" / "out.txt"
    assert manifest == trial_dir / "steps" / "phase 1" / "artifacts" / "manifest.json"
    assert artifact.resolve().is_relative_to(trial_dir.resolve())
    assert manifest.resolve().is_relative_to(trial_dir.resolve())


@pytest.mark.unit
@pytest.mark.parametrize(
    "helper",
    [
        "step_dir",
        "step_agent_dir",
        "step_verifier_dir",
        "step_artifacts_dir",
        "step_artifacts_manifest_path",
    ],
)
@pytest.mark.parametrize(
    "name", ["..", "phase/step", r"phase\step", "C:step", "\x00", "phase\x85step"]
)
def test_all_step_output_helpers_reject_invalid_names(
    tmp_path: Path, helper: str, name: str
) -> None:
    with pytest.raises(ValueError, match="[Ss]tep name"):
        getattr(TrialPaths(tmp_path), helper)(name)


@pytest.mark.unit
@pytest.mark.parametrize("internal", [False, True])
def test_step_manifest_path_rejects_symlinked_leaf(
    tmp_path: Path, internal: bool
) -> None:
    paths = TrialPaths(trial_dir=tmp_path / "trial")
    manifest = paths.step_artifacts_manifest_path("build")
    manifest.parent.mkdir(parents=True)
    target = (paths.trial_dir if internal else tmp_path) / "manifest.json"
    target.touch()
    manifest.symlink_to(target)
    with pytest.raises(ValueError, match="Step output"):
        paths.step_artifacts_manifest_path("build")


@pytest.mark.unit
def test_step_path_helpers(tmp_path: Path) -> None:
    """Per-step paths are under trial_dir/steps/{step_name}/."""
    paths = TrialPaths(trial_dir=tmp_path)

    assert paths.steps_dir == tmp_path / "steps"
    assert paths.step_dir("setup") == tmp_path / "steps" / "setup"
    assert paths.step_agent_dir("setup") == tmp_path / "steps" / "setup" / "agent"
    assert paths.step_verifier_dir("setup") == tmp_path / "steps" / "setup" / "verifier"
    assert (
        paths.step_artifacts_dir("setup") == tmp_path / "steps" / "setup" / "artifacts"
    )
    assert (
        paths.step_artifacts_manifest_path("setup")
        == tmp_path / "steps" / "setup" / "artifacts" / "manifest.json"
    )


@pytest.mark.unit
def test_cleanup_empty_mount_dirs_removes_empty(tmp_path: Path) -> None:
    """cleanup_empty_mount_dirs removes agent/verifier/artifacts when empty."""
    paths = TrialPaths(trial_dir=tmp_path)
    paths.mkdir()

    assert paths.agent_dir.is_dir()
    assert paths.verifier_dir.is_dir()
    assert paths.artifacts_dir.is_dir()

    paths.cleanup_empty_mount_dirs()

    assert not paths.agent_dir.exists()
    assert not paths.verifier_dir.exists()
    assert not paths.artifacts_dir.exists()


@pytest.mark.unit
def test_cleanup_empty_mount_dirs_preserves_non_empty(tmp_path: Path) -> None:
    """Non-empty mount dirs are left alone (important for single-step)."""
    paths = TrialPaths(trial_dir=tmp_path)
    paths.mkdir()

    # Simulate single-step: agent/verifier/artifacts all have content.
    (paths.agent_dir / "trajectory.json").write_text("{}")
    (paths.verifier_dir / "reward.txt").write_text("1.0")
    (paths.artifacts_dir / "manifest.json").write_text("[]")

    paths.cleanup_empty_mount_dirs()

    assert (paths.agent_dir / "trajectory.json").exists()
    assert (paths.verifier_dir / "reward.txt").exists()
    assert (paths.artifacts_dir / "manifest.json").exists()


@pytest.mark.unit
def test_cleanup_empty_mount_dirs_handles_missing(tmp_path: Path) -> None:
    """Missing dirs are a no-op (safe to call multiple times)."""
    paths = TrialPaths(trial_dir=tmp_path)
    # Don't call mkdir() — dirs don't exist.

    paths.cleanup_empty_mount_dirs()  # should not raise

    assert not paths.agent_dir.exists()


@pytest.mark.unit
def test_cleanup_empty_mount_dirs_mixed(tmp_path: Path) -> None:
    """Only empty dirs are removed; non-empty ones stay."""
    paths = TrialPaths(trial_dir=tmp_path)
    paths.mkdir()
    (paths.verifier_dir / "stragglers.log").write_text("oops")

    paths.cleanup_empty_mount_dirs()

    assert not paths.agent_dir.exists()
    assert paths.verifier_dir.exists()
    assert (paths.verifier_dir / "stragglers.log").exists()
    assert not paths.artifacts_dir.exists()
