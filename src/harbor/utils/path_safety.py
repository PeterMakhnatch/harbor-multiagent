import os
from collections.abc import Callable, Sequence
from pathlib import Path, PureWindowsPath


class _TraversalLimits:
    """Count the root and each discovered child, including excluded paths."""

    def __init__(self, max_depth: int, max_entries: int) -> None:
        if (
            isinstance(max_depth, bool)
            or not isinstance(max_depth, int)
            or max_depth < 0
        ):
            raise ValueError("max_depth must be a non-negative integer")
        if (
            isinstance(max_entries, bool)
            or not isinstance(max_entries, int)
            or max_entries < 1
        ):
            raise ValueError("max_entries must be a positive integer")
        self.max_depth = max_depth
        self.max_entries = max_entries
        self.entries = 1

    def children(self, path: Path, child_depth: int) -> list[Path]:
        children: list[Path] = []
        with os.scandir(path) as entries:
            for entry in entries:
                self.entries += 1
                if self.entries > self.max_entries:
                    raise ValueError(f"Tree exceeds max_entries ({self.max_entries})")
                if child_depth > self.max_depth:
                    raise ValueError(f"Tree exceeds max_depth ({self.max_depth})")
                children.append(path / entry.name)
        children.sort(key=lambda child: child.name)
        return children


def validate_input_tree(
    path: Path,
    root: Path,
    *,
    exclude: Callable[[Path], bool] | None = None,
    max_depth: int = 128,
    max_entries: int = 100_000,
) -> None:
    """Check every input, including descendants of task-internal directory links."""
    limits = _TraversalLimits(max_depth, max_entries)
    root = root.resolve()
    checked: set[Path] = set()
    ancestors: set[Path] = set()
    stack = [(path, 0, False)]
    while stack:
        candidate, depth, leaving = stack.pop()
        if leaving:
            ancestors.remove(candidate)
            if exclude is None:
                checked.add(candidate)
            continue
        if exclude is not None and exclude(candidate):
            continue
        resolved = candidate.resolve()
        if not resolved.is_relative_to(root):
            raise ValueError(f"Input paths must stay within the task: {candidate}")
        if not candidate.is_dir():
            continue
        if resolved in ancestors:
            raise ValueError(f"Input directory links must not form cycles: {candidate}")
        if exclude is None and resolved in checked:
            continue
        ancestors.add(resolved)
        stack.append((resolved, depth, True))
        stack.extend(
            (child, depth + 1, False)
            for child in reversed(limits.children(candidate, depth + 1))
        )


def validated_download_path(root: Path, *names: str) -> Path:
    """Keep metadata-derived destinations beneath their root on either platform."""
    destination = root
    for name in names:
        if (
            not name
            or name in {".", ".."}
            or "/" in name
            or "\\" in name
            or "\x00" in name
            or PureWindowsPath(name).drive
        ):
            raise RuntimeError("Unsafe download name: expected one filename component.")
        destination = destination / name
        if destination.is_symlink():
            raise RuntimeError("Download destinations must not contain symbolic links.")
    if not destination.resolve().is_relative_to(root.resolve()):
        raise RuntimeError("Download destination escapes its output directory.")
    return destination


def validate_output_path(path: Path, root: Path) -> None:
    """Allow a caller-selected root, but no redirected descendants."""
    if path.resolve() != root.resolve() / path.relative_to(root):
        raise ValueError(f"Output paths must not traverse symlinks: {path}")


def _validate_transfer_roots(src: Path, dst: Path) -> None:
    source, destination = src.resolve(), dst.resolve()
    if source.is_relative_to(destination) or destination.is_relative_to(source):
        raise ValueError(f"Move source and destination must not overlap: {src}, {dst}")


def directory_move_plan(
    src: Path,
    dst: Path,
    *,
    preserve_dirs: Sequence[Path] = (),
    max_depth: int = 128,
    max_entries: int = 100_000,
) -> list[tuple[Path, Path]]:
    """Validate all traversed directories before returning entries to move."""
    limits = _TraversalLimits(max_depth, max_entries)
    _validate_transfer_roots(src, dst)
    source_root = src.resolve()
    preserved = [path.resolve() for path in preserve_dirs]
    moves: list[tuple[Path, Path]] = []

    stack = [(src, dst, 0)]
    while stack:
        source, target, depth = stack.pop()
        if depth:
            expected_source = source_root / source.relative_to(src)
            if not any(keep.is_relative_to(expected_source) for keep in preserved):
                moves.append((source, target))
                continue
        validate_output_path(source, src)
        validate_output_path(target, dst)
        if target.exists() and not target.is_dir():
            raise ValueError(f"Move destination must be a directory: {target}")
        if not source.exists():
            continue
        stack.extend(
            (child, target / child.name, depth + 1)
            for child in reversed(limits.children(source, depth + 1))
        )
    return moves


def validate_directory_copy(
    src: Path,
    dst: Path,
    *,
    max_depth: int = 128,
    max_entries: int = 100_000,
) -> None:
    """Preflight a copytree with symlinks=True and dirs_exist_ok=True."""
    limits = _TraversalLimits(max_depth, max_entries)
    _validate_transfer_roots(src, dst)

    stack = [(src, dst, 0)]
    while stack:
        source, target, depth = stack.pop()
        validate_output_path(target, dst)
        if source.is_symlink():
            if target.exists() or target.is_symlink():
                raise ValueError(f"Copy destination already exists: {target}")
            continue
        if source.is_junction():
            raise ValueError(f"Copy source must not traverse junctions: {source}")
        source_is_dir = source.is_dir()
        if target.exists() and source_is_dir != target.is_dir():
            raise ValueError(f"Copy destination has a different file type: {target}")
        if source_is_dir:
            stack.extend(
                (child, target / child.name, depth + 1)
                for child in reversed(limits.children(source, depth + 1))
            )
