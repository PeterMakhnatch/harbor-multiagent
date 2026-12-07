from pathlib import Path, PureWindowsPath

import pytest

from harbor.models.task.id import (
    GitTaskId,
    LocalTaskId,
    PackageTaskId,
    normalize_git_task_path,
)


@pytest.mark.unit
@pytest.mark.parametrize(
    ("source", "expected"),
    [
        ("tasks/demo", "tasks/demo"),
        ("tasks/other/../demo", "tasks/demo"),
        ("tasks/demo/child/..", "tasks/demo"),
        ("tasks/demo/child/../../other", "tasks/other"),
        ("tasks/..", "."),
        (".", "."),
    ],
)
def test_git_task_paths_have_consistent_identity(source: str, expected: str) -> None:
    task = GitTaskId(git_url="https://example.com/repo", path=Path(source))
    canonical = GitTaskId(git_url=task.git_url, path=Path(expected))

    assert task == canonical
    assert task.path == Path(expected)
    assert task.get_name() == canonical.get_name()
    assert task.get_local_path() == canonical.get_local_path()
    assert task.model_dump_json() == canonical.model_dump_json()


@pytest.mark.unit
@pytest.mark.parametrize("source", ["..", "../task", "task/../../task", "/task"])
def test_git_task_paths_stay_within_repository(source: str) -> None:
    with pytest.raises(ValueError, match="Git task paths must"):
        GitTaskId(git_url="https://example.com/repo", path=Path(source))


@pytest.mark.unit
@pytest.mark.parametrize(
    "source",
    [
        "C:task",
        "C:/task",
        r"C:\task",
        "tasks/C:task",
        r"\task",
        r"\\server\share\task",
    ],
)
def test_git_task_paths_reject_windows_roots_and_drives(source: str) -> None:
    with pytest.raises(ValueError, match="Git task paths must"):
        normalize_git_task_path(Path(source))
    with pytest.raises(ValueError):
        GitTaskId.model_validate(
            {"git_url": "https://example.com/repo", "path": source}
        )


@pytest.mark.unit
def test_git_task_paths_handle_native_backslashes() -> None:
    source = Path(r"tasks\unused\..\demo")
    if isinstance(source, PureWindowsPath):
        assert normalize_git_task_path(source) == Path("tasks/demo")
        with pytest.raises(ValueError, match="Git task paths must"):
            normalize_git_task_path(Path("tasks/.. /demo"))
    else:
        with pytest.raises(ValueError, match="Git task paths must"):
            normalize_git_task_path(source)


@pytest.mark.unit
@pytest.mark.parametrize("control", ["\x00", "\n", "\x1f", "\x7f", "\x80", "\x9f"])
def test_git_task_paths_reject_controls_before_collapsing(control: str) -> None:
    source = f"tasks/bad{control}/../demo"
    with pytest.raises(ValueError, match="Git task paths must"):
        normalize_git_task_path(Path(source))
    with pytest.raises(ValueError):
        GitTaskId.model_validate(
            {"git_url": "https://example.com/repo", "path": source}
        )


@pytest.mark.unit
@pytest.mark.parametrize("git_url", ["", "   ", "\t", "\u2003"])
def test_git_task_id_rejects_blank_urls(git_url: str) -> None:
    with pytest.raises(ValueError, match="Git URL"):
        GitTaskId(git_url=git_url, path=Path("."))


@pytest.mark.unit
@pytest.mark.parametrize("control", ["\x00", "\n", "\x1f", "\x7f", "\x80", "\x9f"])
def test_git_task_id_rejects_controls_in_url_and_commit(control: str) -> None:
    with pytest.raises(ValueError, match="Git URL"):
        GitTaskId(git_url=f"https://example.com/repo{control}", path=Path("."))
    with pytest.raises(ValueError, match="Git commit ID"):
        GitTaskId(
            git_url="https://example.com/repo",
            git_commit_id=f"main{control}",
            path=Path("."),
        )


@pytest.mark.unit
@pytest.mark.parametrize("commit", [None, "HEAD", "abc123", "refs/heads/feature/demo"])
def test_git_task_id_preserves_refs(commit: str | None) -> None:
    task = GitTaskId(
        git_url="git@example.com:team/repo.git",
        git_commit_id=commit,
        path=Path("."),
    )
    assert task.git_url == "git@example.com:team/repo.git"
    assert task.git_commit_id == commit
    assert task.path == Path(".")


@pytest.mark.unit
def test_local_task_paths_are_not_normalized() -> None:
    path = Path("../tasks/demo")

    assert LocalTaskId(path=path).path == path


@pytest.mark.unit
@pytest.mark.parametrize("field", ["org", "name"])
@pytest.mark.parametrize(
    "value",
    [
        "",
        " ",
        ".",
        "..",
        "team/task",
        r"team\task",
        "C:task",
        "task:name",
        "task?",
        "task.",
        "task ",
        "CON",
        "NUL.txt",
        "task\x00",
        "task\n",
        "task\x1f",
        "task\x7f",
        "task\x80",
        "task\x9f",
    ],
)
def test_package_task_id_rejects_unsafe_components(field: str, value: str) -> None:
    data = {"org": "acme", "name": "demo"}
    data[field] = value
    with pytest.raises(ValueError, match="Package task components"):
        PackageTaskId(**data)


@pytest.mark.unit
@pytest.mark.parametrize("digest", ["abc", "visible-content-hash", "a" * 64])
def test_package_task_id_builds_cache_path(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, digest: str
) -> None:
    root = tmp_path / "cache"
    monkeypatch.setattr("harbor.models.task.id.PACKAGE_CACHE_DIR", root)
    task = PackageTaskId(org="acme.team", name="demo-v1_2", ref=f"sha256:{digest}")
    assert task.get_name() == "acme.team/demo-v1_2"
    assert task.get_local_path() == root / "acme.team" / "demo-v1_2" / digest


@pytest.mark.unit
@pytest.mark.parametrize("ref", [None, "latest", "3"])
def test_package_task_id_requires_resolved_ref(ref: str | None) -> None:
    task = PackageTaskId(org="acme", name="demo", ref=ref)
    assert task.ref == ref
    with pytest.raises(ValueError, match="resolved digest"):
        task.get_local_path()


@pytest.mark.unit
@pytest.mark.parametrize(
    "digest",
    [
        "",
        ".",
        "..",
        "a/b",
        r"a\b",
        "C:abc",
        "a b",
        "abc.",
        "CON",
        "abc\x00",
        "abc\n",
        "abc\x80",
        "abc\x9f",
    ],
)
def test_package_task_id_rejects_unsafe_digests(digest: str) -> None:
    task = PackageTaskId(org="acme", name="demo", ref=f"sha256:{digest}")
    with pytest.raises(ValueError, match="Package task"):
        task.get_local_path()


@pytest.mark.unit
@pytest.mark.parametrize(
    ("link_parts", "inside_root"),
    [
        (("acme",), False),
        (("acme", "demo"), False),
        (("acme", "demo", "abc"), False),
        (("acme", "demo", "abc"), True),
    ],
)
def test_package_task_id_rejects_cache_path_symlink_escape(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    link_parts: tuple[str, ...],
    inside_root: bool,
) -> None:
    root = tmp_path / "cache"
    outside = tmp_path / "outside"
    outside.mkdir()
    link = root.joinpath(*link_parts)
    link.parent.mkdir(parents=True)
    try:
        link.symlink_to(root if inside_root else outside, target_is_directory=True)
    except OSError as error:
        pytest.skip(f"Symlinks are unavailable: {error}")
    monkeypatch.setattr("harbor.models.task.id.PACKAGE_CACHE_DIR", root)
    task = PackageTaskId(org="acme", name="demo", ref="sha256:abc")
    with pytest.raises(ValueError, match="within the package cache"):
        task.get_local_path()


@pytest.mark.unit
def test_package_task_id_accepts_resolved_cache_root(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    actual_root = tmp_path / "actual-cache"
    actual_root.mkdir()
    root = tmp_path / "cache"
    try:
        root.symlink_to(actual_root, target_is_directory=True)
    except OSError as error:
        pytest.skip(f"Symlinks are unavailable: {error}")
    monkeypatch.setattr("harbor.models.task.id.PACKAGE_CACHE_DIR", root)
    task = PackageTaskId(org="acme", name="demo", ref="sha256:abc")
    assert (
        task.get_local_path().resolve()
        == (actual_root / "acme" / "demo" / "abc").resolve()
    )
