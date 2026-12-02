import os
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

_MAX_SELECTED_ENTRIES = 100_000


@dataclass(frozen=True)
class FileSelection:
    """Retained entries relative to a source directory."""

    source_dir: Path
    relative_paths: tuple[Path, ...]
    includes_all_entries: bool = field(default=False, kw_only=True)

    def __post_init__(self) -> None:
        for path in self.relative_paths:
            if path.anchor or ".." in path.parts:
                raise ValueError(f"Selection entries must be source-relative: {path}")
        if Path(".") in self.relative_paths:
            raise ValueError("Selection entries must not include the source root")


def select_files(
    source_dir: Path | str, *, exclude: Callable[[Path], bool] | None = None
) -> FileSelection:
    """Select entries without copying contents or following descendant links."""
    source_dir = Path(os.path.abspath(source_dir))
    if not source_dir.is_dir():
        raise FileNotFoundError(f"Source directory {source_dir} does not exist")
    if exclude is not None and exclude(source_dir):
        return FileSelection(source_dir, ())

    retained: list[Path] = []
    includes_all_entries = True

    stack = [iter(sorted(source_dir.iterdir()))]
    while stack:
        path = next(stack[-1], None)
        if path is None:
            stack.pop()
            continue
        if exclude is not None and exclude(path):
            includes_all_entries = False
            continue
        if len(retained) >= _MAX_SELECTED_ENTRIES:
            raise ValueError(
                f"File selection exceeds {_MAX_SELECTED_ENTRIES} retained entries"
            )
        retained.append(path.relative_to(source_dir))
        if not path.is_symlink() and path.is_dir():
            stack.append(iter(sorted(path.iterdir())))
    return FileSelection(
        source_dir,
        tuple(retained),
        includes_all_entries=includes_all_entries,
    )
