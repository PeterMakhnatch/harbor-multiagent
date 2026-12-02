import hashlib
import os
import subprocess
import sys
from pathlib import Path

import pytest

import harbor.skills
from harbor.skills import compute_skill_digest, resolve_skills


def _make_skill(parent: Path, name: str, content: str = "# skill\n") -> Path:
    skill_dir = parent / name
    skill_dir.mkdir(parents=True)
    (skill_dir / "SKILL.md").write_text(content)
    return skill_dir


def test_resolves_skill_dir_and_skill_root(tmp_path: Path) -> None:
    direct = _make_skill(tmp_path, "direct")
    root = tmp_path / "root"
    _make_skill(root, "alpha")
    _make_skill(root, "beta")

    skills = resolve_skills([direct, root])

    assert [skill.name for skill in skills] == ["alpha", "beta", "direct"]


def test_duplicate_skill_names_use_last_input(tmp_path: Path) -> None:
    first = _make_skill(tmp_path / "first", "demo", "old\n")
    second = _make_skill(tmp_path / "second", "demo", "new\n")

    skills = resolve_skills([first, second])

    assert len(skills) == 1
    assert skills[0].source == second.resolve()


def test_malformed_skills_fail_clearly(tmp_path: Path) -> None:
    missing = tmp_path / "missing"
    with pytest.raises(FileNotFoundError, match="Skill path does not exist"):
        resolve_skills([missing])

    file_path = tmp_path / "file"
    file_path.write_text("x")
    with pytest.raises(ValueError, match="must be a directory"):
        resolve_skills([file_path])

    empty = tmp_path / "empty"
    empty.mkdir()
    with pytest.raises(ValueError, match="must be a skill directory"):
        resolve_skills([empty])

    bad_root = tmp_path / "bad-root"
    (bad_root / "not-a-skill").mkdir(parents=True)
    with pytest.raises(ValueError, match="without SKILL.md"):
        resolve_skills([bad_root])


def test_compute_skill_digest_preserves_path_order_and_framing(tmp_path: Path) -> None:
    files = [
        ("SKILL.md", b"# skill\n"),
        ("a/file", b"\x00\xff" * (64 * 1024) + b"end"),
        ("a.txt", b"another file"),
    ]
    for relative_path, content in reversed(files):
        path = tmp_path / relative_path
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)

    frame = b"".join(
        f"{relative_path}\0{hashlib.sha256(content).hexdigest()}\0".encode()
        for relative_path, content in files
    )

    assert (
        compute_skill_digest(tmp_path) == f"sha256:{hashlib.sha256(frame).hexdigest()}"
    )


@pytest.mark.parametrize("kind", ["file", "directory", "root"])
def test_compute_skill_digest_rejects_symlinks(tmp_path: Path, kind: str) -> None:
    skill_dir = _make_skill(tmp_path, "skill")
    if kind == "file":
        (skill_dir / "link").symlink_to(skill_dir / "SKILL.md")
    elif kind == "directory":
        directory = skill_dir / "subdirectory"
        directory.mkdir()
        (skill_dir / "link").symlink_to(directory, target_is_directory=True)
    else:
        link = tmp_path / "link"
        link.symlink_to(skill_dir, target_is_directory=True)
        skill_dir = link

    with pytest.raises(ValueError):
        compute_skill_digest(skill_dir)


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="Requires named pipes")
def test_compute_skill_digest_rejects_named_pipe(tmp_path: Path) -> None:
    skill_dir = _make_skill(tmp_path, "skill")
    os.mkfifo(skill_dir / "pipe")

    subprocess.run(
        [
            sys.executable,
            "-c",
            "import sys\n"
            "from pathlib import Path\n"
            "from pytest import raises\n"
            "from harbor.skills import compute_skill_digest\n"
            "with raises(ValueError):\n"
            "    compute_skill_digest(Path(sys.argv[1]))\n",
            str(skill_dir),
        ],
        check=True,
        timeout=10,
    )


@pytest.mark.parametrize(
    ("limit", "boundary"),
    [
        ("_MAX_SKILL_FILES", 2),
        ("_MAX_SKILL_FILE_BYTES", 4),
        ("_MAX_SKILL_TOTAL_BYTES", 7),
    ],
)
def test_compute_skill_digest_limits(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, limit: str, boundary: int
) -> None:
    skill_dir = _make_skill(tmp_path, "skill", "abcd")
    nested = skill_dir / "nested"
    nested.mkdir()
    (nested / "file").write_bytes(b"abc")
    expected = compute_skill_digest(skill_dir)

    monkeypatch.setattr(harbor.skills, limit, boundary)
    assert compute_skill_digest(skill_dir) == expected

    monkeypatch.setattr(harbor.skills, limit, boundary - 1)
    with pytest.raises(ValueError):
        compute_skill_digest(skill_dir)


def test_resolve_skills_rejects_symlinked_root(tmp_path: Path) -> None:
    root = tmp_path / "root"
    _make_skill(root, "skill")
    link = tmp_path / "link"
    link.symlink_to(root, target_is_directory=True)

    with pytest.raises(ValueError):
        resolve_skills([link])


@pytest.mark.parametrize("nested", [False, True])
def test_resolve_skills_rejects_symlinked_skill_file(
    tmp_path: Path, nested: bool
) -> None:
    root = tmp_path / "root"
    skill_dir = root / "skill" if nested else root
    skill_dir.mkdir(parents=True)
    manifest = skill_dir / "manifest.txt"
    manifest.write_text("# skill\n")
    (skill_dir / "SKILL.md").symlink_to(manifest)

    with pytest.raises(ValueError):
        resolve_skills([root])


def test_resolve_skills_rejects_child_link_outside_root(tmp_path: Path) -> None:
    root = tmp_path / "root"
    _make_skill(root, "skill")
    other = _make_skill(tmp_path, "other")
    (root / "link").symlink_to(other, target_is_directory=True)

    with pytest.raises(ValueError):
        resolve_skills([root])
