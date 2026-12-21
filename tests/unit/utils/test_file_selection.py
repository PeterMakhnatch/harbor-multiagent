import hashlib
import os
import subprocess
import sys
from pathlib import Path

import pytest

from harbor.utils import container_cache, file_selection
from harbor.utils.container_cache import docker_build_context_hash
from harbor.utils.file_selection import FileSelection, select_files

pytestmark = pytest.mark.unit


def test_generic_selection_does_not_apply_task_policy(tmp_path: Path) -> None:
    (tmp_path / ".harborignore").write_text("*\n")
    (tmp_path / "file.txt").write_text("data")

    selection = select_files(tmp_path)

    assert selection.relative_paths == (Path(".harborignore"), Path("file.txt"))
    assert selection.includes_all_entries


def test_excluded_directories_are_pruned_with_their_descendants(tmp_path: Path) -> None:
    (tmp_path / "excluded").mkdir()
    (tmp_path / "excluded/file.txt").write_text("data")
    (tmp_path / "kept").mkdir()
    (tmp_path / "kept/file.txt").write_text("data")

    selection = select_files(tmp_path, exclude=lambda path: path.name == "excluded")

    assert selection.relative_paths == (Path("kept"), Path("kept/file.txt"))
    assert not selection.includes_all_entries


def test_explicit_selection_does_not_claim_to_include_entire_tree(
    tmp_path: Path,
) -> None:
    (tmp_path / "kept.txt").write_text("data")
    (tmp_path / "omitted.txt").write_text("data")

    selection = FileSelection(tmp_path, (Path("kept.txt"),))

    assert not selection.includes_all_entries


@pytest.mark.parametrize(
    "relative_path",
    [
        Path(".."),
        Path("a/../../b"),
        Path("/etc"),
        pytest.param(
            Path("C:etc"),
            marks=pytest.mark.skipif(os.name != "nt", reason="Windows drive paths"),
        ),
        pytest.param(
            Path("C:/etc"),
            marks=pytest.mark.skipif(os.name != "nt", reason="Windows drive paths"),
        ),
    ],
)
def test_selection_rejects_non_relative_entries(
    tmp_path: Path, relative_path: Path
) -> None:
    with pytest.raises(ValueError, match="source-relative"):
        FileSelection(tmp_path, (relative_path,))


def test_selection_rejects_root_as_retained_entry(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="source root"):
        FileSelection(tmp_path, (Path("."),))


def test_selection_handles_deep_directory_tree(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    directories = tuple(Path(*(["d"] * level)) for level in range(1, 1251))
    expected = (*directories, directories[-1] / "leaf.txt")
    paths = (tmp_path, *(tmp_path / path for path in expected))
    children = dict(zip(paths[:-1], paths[1:]))

    with monkeypatch.context() as patch:
        patch.setattr(Path, "iterdir", lambda path: iter((children[path],)))
        patch.setattr(Path, "is_dir", lambda path: path in children)
        patch.setattr(Path, "is_symlink", lambda path: False)
        selection = select_files(tmp_path)

    assert selection.relative_paths == expected
    assert selection.includes_all_entries


def test_selection_orders_depth_first_and_caps_retained_entries(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "z.txt").touch()
    (tmp_path / "a/b").mkdir(parents=True)
    (tmp_path / "a/z.txt").touch()
    (tmp_path / "a/b/first.txt").touch()
    (tmp_path / "ignored").mkdir()
    (tmp_path / "ignored/child.txt").touch()
    expected = tuple(
        Path(name) for name in ("a", "a/b", "a/b/first.txt", "a/z.txt", "z.txt")
    )
    monkeypatch.setattr(file_selection, "_MAX_SELECTED_ENTRIES", len(expected))

    def exclude(path: Path) -> bool:
        return path.name == "ignored"

    selection = select_files(tmp_path, exclude=exclude)
    assert selection.relative_paths == expected
    assert not selection.includes_all_entries

    (tmp_path / "overflow.txt").touch()
    with pytest.raises(ValueError):
        select_files(tmp_path, exclude=exclude)


def test_context_hash_preserves_digest_format(tmp_path: Path) -> None:
    context = tmp_path / "context"
    (context / "a-dir").mkdir(parents=True)
    files = [
        (Path("a.txt"), b"a"),
        (Path("z.txt"), b"\xff\x00" * 32_769),
        (Path("a-dir/inner.txt"), b"nested"),
    ]
    for relative_path, content in reversed(files):
        (context / relative_path).write_bytes(content)
    dockerfile = tmp_path / "Containerfile"
    dockerfile.write_bytes(b"FROM scratch\n")

    expected = hashlib.blake2b(digest_size=8)
    expected.update(b"ContainerfileFROM scratch\n")
    for relative_path, content in files:
        mode = (context / relative_path).stat().st_mode
        expected.update(str(relative_path).encode())
        expected.update(mode.to_bytes(4, "little"))
        expected.update(len(content).to_bytes(8, "little"))
        expected.update(content)
    expected.update(b"platform\0linux/arm64\0build_args\0A=one\0Z=two\0")

    options = dict(context=context, dockerfile_path=dockerfile)
    digest = docker_build_context_hash(
        **options, build_args={"Z": "two", "A": "one"}, platform="linux/arm64"
    )
    assert digest == expected.hexdigest()
    assert digest == docker_build_context_hash(
        **options, build_args={"A": "one", "Z": "two"}, platform="linux/arm64"
    )
    assert digest != docker_build_context_hash(
        **options, build_args={"A": "changed", "Z": "two"}, platform="linux/arm64"
    )
    assert digest != docker_build_context_hash(
        **options, build_args={"A": "one", "Z": "two"}, platform="linux/amd64"
    )


@pytest.mark.parametrize("is_directory", [False, True], ids=["file", "directory"])
def test_context_hash_uses_symlink_text(tmp_path: Path, is_directory: bool) -> None:
    context = tmp_path / "context"
    context.mkdir()
    target = tmp_path / "outside"
    if is_directory:
        target.mkdir()
        data = target / "file.txt"
    else:
        data = target
    data.write_bytes(b"before")
    link = context / "link"
    link.symlink_to("../outside", target_is_directory=is_directory)

    stat = link.lstat()
    expected = hashlib.blake2b(digest_size=8)
    expected.update(b"link")
    expected.update(stat.st_mode.to_bytes(4, "little"))
    expected.update(stat.st_size.to_bytes(8, "little"))
    expected.update(os.readlink(link).encode())

    assert docker_build_context_hash(context=context) == expected.hexdigest()
    data.write_bytes(b"changed referent contents")
    assert docker_build_context_hash(context=context) == expected.hexdigest()


def test_context_hash_rejects_symlink_dockerfile(tmp_path: Path) -> None:
    context = tmp_path / "context"
    context.mkdir()
    target = tmp_path / "outside"
    target.write_bytes(b"FROM scratch\n")
    dockerfile = tmp_path / "Dockerfile"
    dockerfile.symlink_to(target)

    with pytest.raises(ValueError):
        docker_build_context_hash(context=context, dockerfile_path=dockerfile)


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="Requires POSIX FIFOs")
@pytest.mark.parametrize("is_dockerfile", [False, True], ids=["context", "dockerfile"])
def test_context_hash_rejects_fifo(tmp_path: Path, is_dockerfile: bool) -> None:
    context = tmp_path / "context"
    context.mkdir()
    fifo = (tmp_path if is_dockerfile else context) / "fifo"
    os.mkfifo(fifo)
    script = """
import sys
from pathlib import Path
from harbor.utils.container_cache import docker_build_context_hash

try:
    docker_build_context_hash(
        context=Path(sys.argv[1]),
        dockerfile_path=Path(sys.argv[2]) if sys.argv[2] else None,
    )
except ValueError:
    pass
else:
    raise AssertionError("Expected ValueError for a FIFO")
"""
    subprocess.run(
        [
            sys.executable,
            "-c",
            script,
            str(context),
            str(fifo) if is_dockerfile else "",
        ],
        check=True,
        timeout=5,
    )


def test_context_hash_caps_context_entries(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    context = tmp_path / "context"
    context.mkdir()
    dockerfile = tmp_path / "Dockerfile"
    dockerfile.write_bytes(b"FROM scratch\n")
    (context / "a").touch()
    (context / "b").touch()
    options = dict(context=context, dockerfile_path=dockerfile)
    expected = docker_build_context_hash(**options)
    monkeypatch.setattr(container_cache, "_MAX_CONTEXT_FILES", 2)
    assert docker_build_context_hash(**options) == expected

    (context / "c").touch()
    with pytest.raises(ValueError):
        docker_build_context_hash(**options)


@pytest.mark.parametrize(
    "external_dockerfile", [False, True], ids=["context", "dockerfile"]
)
def test_context_hash_caps_individual_file_bytes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, external_dockerfile: bool
) -> None:
    context = tmp_path / "context"
    context.mkdir()
    target = tmp_path / "Dockerfile" if external_dockerfile else context / "file"
    target.write_bytes(b"abc")
    options = dict(
        context=context, dockerfile_path=target if external_dockerfile else None
    )
    expected = docker_build_context_hash(**options)
    monkeypatch.setattr(container_cache, "_MAX_CONTEXT_FILE_BYTES", 3)
    assert docker_build_context_hash(**options) == expected

    target.write_bytes(b"abcd")
    with pytest.raises(ValueError):
        docker_build_context_hash(**options)


@pytest.mark.parametrize(
    ("file_count", "external_dockerfile"),
    [(2, False), (2, True), (0, True)],
    ids=["context", "combined", "dockerfile"],
)
def test_context_hash_caps_total_file_bytes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    file_count: int,
    external_dockerfile: bool,
) -> None:
    context = tmp_path / "context"
    context.mkdir()
    for index in range(file_count):
        (context / str(index)).write_bytes(b"ab")
    dockerfile = tmp_path / "Dockerfile" if external_dockerfile else None
    if dockerfile is not None:
        dockerfile.write_bytes(b"cd")
    options = dict(context=context, dockerfile_path=dockerfile)
    expected = docker_build_context_hash(**options)
    limit = 2 * (file_count + external_dockerfile)
    monkeypatch.setattr(container_cache, "_MAX_CONTEXT_TOTAL_BYTES", limit)
    assert docker_build_context_hash(**options) == expected

    target = dockerfile if dockerfile is not None else context / "0"
    target.write_bytes(b"xyz")
    with pytest.raises(ValueError):
        docker_build_context_hash(**options)
