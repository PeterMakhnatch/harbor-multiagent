import logging
import os
import shutil
import stat
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path, PurePosixPath, PureWindowsPath

from harbor.utils.file_selection import FileSelection

logger = logging.getLogger(__name__)


def _validate_relative_path(path: Path) -> None:
    value = os.fspath(path)
    posix_path = PurePosixPath(value)
    windows_path = PureWindowsPath(value)
    if not value or posix_path == PurePosixPath("."):
        raise ValueError(
            f"Selection entries must be non-empty and not the source root: {path!r}"
        )
    if any(ord(character) <= 0x1F or ord(character) == 0x7F for character in value):
        raise ValueError(
            f"Selection entries must not contain control characters: {path!r}"
        )
    if posix_path.is_absolute() or windows_path.drive or windows_path.root:
        raise ValueError(
            f"Selection entries must be relative paths without drive or root "
            f"prefixes: {path!r}"
        )
    if ".." in posix_path.parts or ".." in windows_path.parts:
        raise ValueError(
            f"Selection entries must not contain '..' components: {path!r}"
        )


def _assert_contained(
    path: Path, root: Path, *, root_description: str, follow_leaf: bool
) -> None:
    if not path.parent.resolve().is_relative_to(root):
        raise ValueError(f"Selection entry parent escapes {root_description}: {path}")
    if follow_leaf and not path.resolve().is_relative_to(root):
        raise ValueError(f"Selection entry escapes {root_description}: {path}")


@contextmanager
def selected_directory(selection: FileSelection) -> Iterator[Path]:
    """Yield the original tree or a filtered tree for a directory-based consumer."""
    for relative_path in selection.relative_paths:
        _validate_relative_path(relative_path)

    if selection.includes_all_entries:
        yield selection.source_dir
        return

    source_dir = Path(os.path.abspath(selection.source_dir))
    source_root = source_dir.resolve()
    symlinks = {
        path for path in selection.relative_paths if (source_dir / path).is_symlink()
    }
    for path in selection.relative_paths:
        if any(parent in symlinks for parent in path.parents):
            raise ValueError(
                f"Selection entries must not descend into symlinks: {path}"
            )
        source = source_dir / path
        _assert_contained(
            source,
            source_root,
            root_description="source directory",
            follow_leaf=not source.is_symlink(),
        )

    with tempfile.TemporaryDirectory(prefix="harbor-selected-") as temporary:
        directory = Path(temporary) / source_dir.name
        created_directories: set[Path] = set()
        directory_sources: dict[Path, Path] = {directory: source_root}
        unpreserved_groups: set[int] = set()

        def copy_metadata(source: Path, destination: Path) -> None:
            if os.name != "nt":
                group = source.lstat().st_gid
                if destination.lstat().st_gid != group:
                    try:
                        os.chown(destination, -1, group, follow_symlinks=False)
                    except (OSError, NotImplementedError) as error:
                        if group not in unpreserved_groups:
                            unpreserved_groups.add(group)
                            logger.warning(
                                "Cannot preserve group %s while staging %s; "
                                "group-based access may change: %s",
                                group,
                                source_dir,
                                error,
                            )
            # Changing group can clear special permission bits.
            shutil.copystat(source, destination, follow_symlinks=False)

        def make_directory(path: Path) -> None:
            missing = []
            while not path.exists():
                missing.append(path)
                path = path.parent
            for parent in reversed(missing):
                parent.mkdir()
                created_directories.add(parent)

        try:
            make_directory(directory)
            staging_root = directory.resolve()
            for relative_path in selection.relative_paths:
                source = source_dir / relative_path
                destination = directory / relative_path
                mode = source.lstat().st_mode
                source_is_symlink = stat.S_ISLNK(mode)
                _assert_contained(
                    destination,
                    staging_root,
                    root_description="staging directory",
                    follow_leaf=not source_is_symlink,
                )
                make_directory(destination.parent)
                if source_is_symlink:
                    link = os.readlink(source)
                    destination.symlink_to(link, target_is_directory=source.is_dir())
                    copy_metadata(source, destination)
                elif stat.S_ISDIR(mode):
                    make_directory(destination)
                    directory_sources[destination] = source
                elif stat.S_ISFIFO(mode):
                    os.mkfifo(destination)
                    copy_metadata(source, destination)
                elif stat.S_ISREG(mode):
                    if os.name != "nt":
                        try:
                            os.link(source, destination)
                        except OSError:
                            shutil.copyfile(source, destination)
                            copy_metadata(source, destination)
                    else:
                        shutil.copyfile(source, destination)
                        copy_metadata(source, destination)
                else:
                    raise ValueError(f"Unsupported special file in selection: {source}")

            for destination, source in sorted(
                directory_sources.items(),
                key=lambda item: len(item[0].parts),
                reverse=True,
            ):
                copy_metadata(source, destination)
            yield directory
        finally:
            # TemporaryDirectory may chmod files on failure; never let it chmod hardlinks.
            for path in sorted(created_directories, key=lambda path: len(path.parts)):
                if not path.is_symlink() and path.is_dir():
                    path.chmod(path.stat().st_mode | stat.S_IRWXU)
