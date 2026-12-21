import sys
from functools import partial
from pathlib import Path

import pytest

from harbor.utils.path_safety import (
    directory_move_plan,
    validate_directory_copy,
    validate_input_tree,
    validate_output_path,
    validated_download_path,
)

pytestmark = pytest.mark.unit


@pytest.fixture(params=["input", "move", "copy"])
def walker_kind(request: pytest.FixtureRequest) -> str:
    return request.param


def _walker(kind: str, src: Path, dst: Path, *, preserve_dirs: tuple[Path, ...] = ()):
    if kind == "input":
        return partial(validate_input_tree, src, src)
    if kind == "move":
        return partial(directory_move_plan, src, dst, preserve_dirs=preserve_dirs)
    assert kind == "copy"
    return partial(validate_directory_copy, src, dst)


def test_deep_tree(walker_kind: str, tmp_path: Path):
    src = tmp_path / "src"
    dst = tmp_path / "dst"
    src.mkdir()
    deepest = src
    for _ in range(160):
        deepest = deepest / "d"
        deepest.mkdir()
    (deepest / "leaf").touch()

    walk = _walker(walker_kind, src, dst, preserve_dirs=(deepest,))
    recursion_limit = sys.getrecursionlimit()
    try:
        sys.setrecursionlimit(150)
        walk(max_depth=200)
    finally:
        sys.setrecursionlimit(recursion_limit)
    walk(max_depth=161, max_entries=162)
    with pytest.raises(ValueError):
        walk()
    with pytest.raises(ValueError):
        walk(max_depth=160)
    with pytest.raises(ValueError):
        walk(max_depth=200, max_entries=161)

    if walker_kind == "move":
        assert directory_move_plan(src, dst, max_depth=1, max_entries=2) == [
            (src / "d", dst / "d")
        ]


def test_exact_tree_budgets(walker_kind: str, tmp_path: Path):
    src = tmp_path / "src"
    src.mkdir()
    walk = _walker(walker_kind, src, tmp_path / "dst")
    walk(max_depth=0, max_entries=1)

    for name in ("d", "c", "b", "a"):
        (src / name).touch()
    walk(max_depth=1, max_entries=5)
    with pytest.raises(ValueError):
        walk(max_entries=4)
    with pytest.raises(ValueError):
        walk(max_depth=0)


@pytest.mark.parametrize(
    ("max_depth", "max_entries"),
    [
        (-1, 1),
        (0, 0),
        (0, -1),
        (True, 1),
        (False, 1),
        (0, True),
        (0, False),
        (1.5, 1),
        (0, "2"),
    ],
)
def test_invalid_bounds(
    walker_kind: str, tmp_path: Path, max_depth: int, max_entries: int
):
    src = tmp_path / "src"
    src.mkdir()
    walk = _walker(walker_kind, src, tmp_path / "dst")
    with pytest.raises(ValueError):
        walk(max_depth=max_depth, max_entries=max_entries)


def test_input_link_stays_in_root(tmp_path: Path):
    root = tmp_path / "root"
    root.mkdir()
    outside = tmp_path / "other-directory"
    outside.mkdir()
    (root / "alias").symlink_to(outside, target_is_directory=True)
    with pytest.raises(ValueError, match="Input paths must stay within the task"):
        validate_input_tree(root, root)


def test_input_directory_cycle(tmp_path: Path):
    child = tmp_path / "child"
    child.mkdir()
    (child / "parent").symlink_to(tmp_path, target_is_directory=True)
    with pytest.raises(ValueError, match="Input directory links must not form cycles"):
        validate_input_tree(tmp_path, tmp_path)


def test_excluded_subtrees_are_charged_but_not_descended(tmp_path: Path):
    excluded = tmp_path / "excluded"
    excluded.mkdir()
    (excluded / "leaf").touch()
    kept = tmp_path / "kept"
    kept.touch()
    seen: list[Path] = []

    def exclude(path: Path) -> bool:
        seen.append(path)
        return path == excluded

    validate_input_tree(tmp_path, tmp_path, exclude=exclude, max_entries=3)
    assert seen == [tmp_path, excluded, kept]
    with pytest.raises(ValueError):
        validate_input_tree(tmp_path, tmp_path, exclude=exclude, max_entries=2)
    with pytest.raises(ValueError):
        validate_input_tree(tmp_path, tmp_path, exclude=exclude, max_depth=0)
    validate_input_tree(
        tmp_path, tmp_path, exclude=lambda path: path == tmp_path, max_entries=1
    )


def test_input_alias_exclusions_are_path_specific(tmp_path: Path):
    target = tmp_path / "target"
    target.mkdir()
    leaf = target / "leaf"
    leaf.touch()
    alias = tmp_path / "alias"
    alias.symlink_to(target, target_is_directory=True)
    seen: list[Path] = []

    def exclude(path: Path) -> bool:
        seen.append(path)
        return path == alias / "leaf"

    validate_input_tree(tmp_path, tmp_path, max_entries=4)
    validate_input_tree(tmp_path, tmp_path, exclude=exclude, max_entries=5)
    assert seen == [tmp_path, alias, alias / "leaf", target, leaf]
    with pytest.raises(ValueError):
        validate_input_tree(tmp_path, tmp_path, exclude=exclude, max_entries=4)


@pytest.mark.parametrize(("use_exclude", "entry_count"), [(False, 7), (True, 9)])
def test_input_shared_directory_budget(
    tmp_path: Path, use_exclude: bool, entry_count: int
):
    shared = tmp_path / "a-shared"
    shared.mkdir()
    (shared / "leaf").touch()
    for name in ("left", "right"):
        branch = tmp_path / name
        branch.mkdir()
        (branch / "shared").symlink_to(shared, target_is_directory=True)

    def exclude_nothing(path: Path) -> bool:
        return False

    exclude = exclude_nothing if use_exclude else None
    validate_input_tree(tmp_path, tmp_path, exclude=exclude, max_entries=entry_count)
    with pytest.raises(ValueError):
        validate_input_tree(
            tmp_path, tmp_path, exclude=exclude, max_entries=entry_count - 1
        )


def test_download_path(tmp_path: Path):
    assert validated_download_path(tmp_path, "nested", "artifact.txt") == (
        tmp_path / "nested" / "artifact.txt"
    )
    assert validated_download_path(tmp_path) == tmp_path
    root = tmp_path / "root"
    root.symlink_to(tmp_path, target_is_directory=True)
    assert validated_download_path(root, "artifact.txt") == root / "artifact.txt"


@pytest.mark.parametrize("name", ["", ".", "..", "a/b", "a\\b", "C:relative", "a\x00b"])
def test_download_path_rejects_non_components(tmp_path: Path, name: str):
    with pytest.raises(RuntimeError, match="Unsafe download name"):
        validated_download_path(tmp_path, "valid", name)


def test_download_path_rejects_descendant_symlink(tmp_path: Path):
    target = tmp_path / "target"
    target.mkdir()
    (tmp_path / "alias").symlink_to(target, target_is_directory=True)
    with pytest.raises(RuntimeError, match="must not contain symbolic links"):
        validated_download_path(tmp_path, "alias", "artifact.txt")


def test_output_path_accepts_selected_root_but_not_redirected_descendants(
    tmp_path: Path,
):
    target = tmp_path / "target"
    target.mkdir()
    root = tmp_path / "root"
    root.symlink_to(target, target_is_directory=True)
    validate_output_path(root / "nested" / "file", root)

    (target / "real").mkdir()
    (target / "alias").symlink_to(target / "real", target_is_directory=True)
    with pytest.raises(ValueError, match="Output paths must not traverse symlinks"):
        validate_output_path(root / "alias" / "file", root)
    with pytest.raises(ValueError):
        validate_output_path(tmp_path / "other", root)


def test_move_plan_is_sorted_preorder(tmp_path: Path):
    src = tmp_path / "src"
    dst = tmp_path / "dst"
    preserved = src / "b-dir" / "b-dir"
    preserved.mkdir(parents=True)
    (dst / "b-dir" / "b-dir").mkdir(parents=True)
    entries = [
        "a-file",
        "b-dir/a-file",
        "b-dir/b-dir/nested-file",
        "b-dir/z-file",
        "c-file",
    ]
    for name in reversed(entries):
        (src / name).touch()

    assert directory_move_plan(src, dst, preserve_dirs=(preserved,)) == [
        (src / name, dst / name) for name in entries
    ]


@pytest.mark.parametrize("nested", [False, True])
def test_move_plan_rejects_file_as_destination_directory(tmp_path: Path, nested: bool):
    src = tmp_path / "src"
    dst = tmp_path / "dst"
    preserved = src / "preserved"
    preserved.mkdir(parents=True)
    if nested:
        dst.mkdir()
        (dst / "preserved").touch()
    else:
        dst.touch()
    with pytest.raises(ValueError, match="Move destination must be a directory"):
        directory_move_plan(src, dst, preserve_dirs=(preserved,))


def test_move_plan_missing_source(tmp_path: Path):
    assert directory_move_plan(tmp_path / "missing", tmp_path / "dst") == []


@pytest.mark.parametrize("transfer", [directory_move_plan, validate_directory_copy])
def test_overlapping_transfer_roots(tmp_path: Path, transfer):
    child = tmp_path / "child"
    child.mkdir()
    for src, dst in ((tmp_path, child), (child, tmp_path), (tmp_path, tmp_path)):
        with pytest.raises(ValueError, match="must not overlap"):
            transfer(src, dst)


def test_transfer_rejects_redirected_destination_directory(tmp_path: Path):
    src = tmp_path / "src"
    dst = tmp_path / "dst"
    preserved = src / "entry"
    preserved.mkdir(parents=True)
    actual = dst / "actual"
    actual.mkdir(parents=True)
    (dst / "entry").symlink_to(actual, target_is_directory=True)
    with pytest.raises(ValueError, match="Output paths must not traverse symlinks"):
        directory_move_plan(src, dst, preserve_dirs=(preserved,))
    with pytest.raises(ValueError, match="Output paths must not traverse symlinks"):
        validate_directory_copy(src, dst)


def test_copy_link_is_opaque_and_rejects_collision(tmp_path: Path):
    src = tmp_path / "src"
    dst = tmp_path / "dst"
    src.mkdir()
    dst.mkdir()
    target = tmp_path / "target"
    target.mkdir()
    (target / "leaf").touch()
    (src / "alias").symlink_to(target, target_is_directory=True)
    validate_directory_copy(src, dst, max_depth=1, max_entries=2)
    (dst / "alias").mkdir()
    with pytest.raises(ValueError, match="Copy destination already exists"):
        validate_directory_copy(src, dst)


@pytest.mark.parametrize("source_is_dir", [False, True])
def test_copy_rejects_file_type_mismatch(tmp_path: Path, source_is_dir: bool):
    src = tmp_path / "src"
    dst = tmp_path / "dst"
    for root in (src, dst):
        (root / "a").mkdir(parents=True)
    directory = src if source_is_dir else dst
    file = dst if source_is_dir else src
    for name in ("z", "a/entry"):
        (directory / name).mkdir()
        (file / name).touch()
    with pytest.raises(
        ValueError, match="Copy destination has a different file type"
    ) as exc:
        validate_directory_copy(src, dst)
    assert str(exc.value).endswith(str(dst / "a/entry"))


def test_copy_accepts_existing_matching_types(tmp_path: Path):
    src = tmp_path / "src"
    dst = tmp_path / "dst"
    for root in (src, dst):
        (root / "nested").mkdir(parents=True)
        (root / "nested" / "file").touch()
    validate_directory_copy(src, dst)
