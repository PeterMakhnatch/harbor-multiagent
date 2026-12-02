from __future__ import annotations

import os
import tarfile
from pathlib import Path

import pytest
from hyperbrowser.client.managers.sandboxes.image_build import (
    package_docker_build_context_manifest,
)

from harbor.environments.hyperbrowser import image_context


@pytest.fixture
def context(tmp_path: Path) -> Path:
    root = tmp_path / "context"
    root.mkdir()
    (root / "Dockerfile").write_text("FROM scratch\nCOPY . /app\n")
    return root


def _hash(context: Path) -> str:
    return image_context.hyperbrowser_docker_build_context_hash(
        context=context, dockerfile_path=context / "Dockerfile"
    )


@pytest.mark.parametrize("name", [".dockerignore", "Dockerfile.dockerignore"])
@pytest.mark.parametrize("data", [b"\xff", b"some\x00pattern", b"!\n", b"[\n"])
def test_rejects_invalid_selected_ignore(context: Path, name: str, data: bytes) -> None:
    (context / name).write_bytes(data)
    with pytest.raises(ValueError):
        _hash(context)


@pytest.mark.parametrize("name", [".dockerignore", "Dockerfile.dockerignore"])
def test_rejects_ignore_symlinks(context: Path, name: str) -> None:
    (context / "rules").write_text("ignored\n")
    (context / name).symlink_to("rules")
    with pytest.raises(ValueError, match="dockerignore"):
        _hash(context)


@pytest.mark.parametrize("name", [".dockerignore", "Dockerfile.dockerignore"])
def test_rejects_non_file_ignore(context: Path, name: str) -> None:
    (context / name).mkdir()
    with pytest.raises(ValueError, match="dockerignore"):
        _hash(context)


def test_rejects_dockerfile_outside_context(context: Path) -> None:
    other = context.parent / "Dockerfile"
    other.write_text("FROM scratch\n")
    with pytest.raises(ValueError):
        image_context.hyperbrowser_docker_build_context_hash(
            context=context, dockerfile_path=other
        )


def test_rejects_symlinked_dockerfile(context: Path) -> None:
    dockerfile = context / "Dockerfile"
    dockerfile.rename(context / "buildfile")
    dockerfile.symlink_to("buildfile")
    with pytest.raises(ValueError, match="Dockerfile"):
        _hash(context)


@pytest.mark.parametrize("ignored", [False, True])
def test_rejects_outside_link_even_in_ignored_tree(
    context: Path, ignored: bool
) -> None:
    outside = context.parent / "outside.txt"
    outside.write_text("outside context\n")
    folder = context / "folder"
    folder.mkdir()
    if ignored:
        (context / ".dockerignore").write_text("folder\n")
    (folder / "link").symlink_to("../../outside.txt")
    with pytest.raises(ValueError, match="symlink"):
        _hash(context)


def test_rejects_directory_links(context: Path) -> None:
    (context / "folder").mkdir()
    (context / "link").symlink_to("folder", target_is_directory=True)
    with pytest.raises(ValueError, match="symlink"):
        _hash(context)


def test_rejects_hardlinked_regular_files(context: Path) -> None:
    source = context / "source"
    source.write_text("source\n")
    os.link(source, context / "alias")
    with pytest.raises(ValueError, match="Unsafe build context entry"):
        _hash(context)


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="requires named pipes")
def test_rejects_special_files(context: Path) -> None:
    os.mkfifo(context / "pipe")
    with pytest.raises(ValueError, match="Unsafe build context entry"):
        _hash(context)


def test_limits_control_size(context: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(image_context, "_MAX_CONTROL_BYTES", 32)
    (context / ".dockerignore").write_text("#" * 33)
    with pytest.raises(ValueError, match="oversized"):
        _hash(context)


def test_limits_individual_file_size(
    context: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(image_context, "_MAX_FILE_BYTES", 32)
    (context / "payload").write_bytes(b"x" * 33)
    with pytest.raises(ValueError, match="Oversized build context"):
        _hash(context)


def test_limits_total_size(context: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(image_context, "_MAX_CONTEXT_BYTES", 60)
    (context / "a").write_bytes(b"x" * 20)
    (context / "b").write_bytes(b"y" * 20)
    with pytest.raises(ValueError, match="Oversized build context"):
        _hash(context)


def test_limits_context_entries(context: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(image_context, "_MAX_CONTEXT_ENTRIES", 2)
    (context / "a").touch()
    (context / "b").touch()
    with pytest.raises(ValueError, match="Too many build context entries"):
        _hash(context)


def test_literal_pruning_agrees_with_sdk(
    context: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(image_context, "_MAX_FILE_BYTES", 32)
    (context / ".dockerignore").write_text(" #ignored\n")
    ignored = context / "#ignored"
    ignored.mkdir()
    payload = ignored / "payload"
    payload.write_bytes(b"x" * 64)
    first = _hash(context)
    payload.write_bytes(b"y" * 64)
    assert _hash(context) == first

    packaged = package_docker_build_context_manifest(context)
    try:
        names: set[str] = set()
        for bundle in packaged.bundles.values():
            with tarfile.open(bundle.path) as archive:
                names.update(archive.getnames())
        assert "Dockerfile" in names
        assert "#ignored/payload" not in names
    finally:
        packaged.cleanup()


def test_wildcards_ignore_large_files_and_reinclusion_hashes_parent(
    context: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(image_context, "_MAX_FILE_BYTES", 64)
    (context / ".dockerignore").write_text("*.env\nfolder\n!folder/keep\n")
    ignored = context / "unused.env"
    ignored.write_bytes(b"x" * 128)
    folder = context / "folder"
    folder.mkdir()
    kept = folder / "keep"
    kept.write_text("first\n")
    first = _hash(context)
    ignored.write_bytes(b"y" * 128)
    assert _hash(context) == first
    folder.chmod(folder.stat().st_mode ^ 0o020)
    second = _hash(context)
    assert second != first
    kept.write_text("second\n")
    assert _hash(context) != second
