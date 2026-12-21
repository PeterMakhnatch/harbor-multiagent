import subprocess
from pathlib import Path
from unittest.mock import Mock, call

import pytest

from harbor.cli import cache
from harbor.utils.git import select_ls_remote_sha

pytestmark = pytest.mark.unit

IMAGES_COMMAND = ["docker", "images", "--format", "{{.Repository}}:{{.Tag}}"]


@pytest.fixture
def cache_dir(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    return home / ".cache" / "harbor"


def completed_docker(
    command: list[str], stdout: str = ""
) -> subprocess.CompletedProcess:
    return subprocess.CompletedProcess(command, returncode=0, stdout=stdout)


def printed_output(console: Mock) -> str:
    return "\n".join(str(item.args[0]) for item in console.print.call_args_list)


def test_clean_sizes_only_regular_files_with_lstat_and_tolerates_races(
    monkeypatch: pytest.MonkeyPatch, cache_dir: Path, tmp_path: Path
) -> None:
    cache_dir.mkdir(parents=True)
    regular = cache_dir / "regular"
    regular.write_bytes(b"a" * (2 * 1024 * 1024))
    target = tmp_path / "target"
    target.write_bytes(b"b" * (4 * 1024 * 1024))
    (cache_dir / "linked").symlink_to(target)
    racing = cache_dir / "racing"
    racing.write_bytes(b"c" * (8 * 1024 * 1024))

    original_lstat = Path.lstat
    lstat_paths = []

    def lstat_with_race(path: Path):
        lstat_paths.append(path)
        if path == racing:
            raise OSError("file disappeared")
        return original_lstat(path)

    monkeypatch.setattr(Path, "lstat", lstat_with_race)
    console = Mock()
    monkeypatch.setattr(cache, "console", console)

    cache.clean(force=True, dry=True, no_docker=True)

    assert racing in lstat_paths
    assert "2.00 MB" in printed_output(console)


@pytest.mark.parametrize("dangling", [False, True], ids=["directory", "dangling"])
def test_clean_warns_and_never_removes_symlinked_cache_directory(
    monkeypatch: pytest.MonkeyPatch, cache_dir: Path, tmp_path: Path, dangling: bool
) -> None:
    cache_dir.parent.mkdir(parents=True)
    target = tmp_path / "actual-cache"
    if not dangling:
        target.mkdir()
    cache_dir.symlink_to(target, target_is_directory=True)
    rmtree = Mock()
    console = Mock()
    monkeypatch.setattr(cache.shutil, "rmtree", rmtree)
    monkeypatch.setattr(cache, "console", console)

    cache.clean(force=True, no_docker=True)

    rmtree.assert_not_called()
    assert "symlink" in printed_output(console).lower()


def test_clean_filters_docker_output_and_uses_subprocess_timeouts(
    monkeypatch: pytest.MonkeyPatch, cache_dir: Path
) -> None:
    output = "\n".join(
        [
            "",
            "-rf",
            "alexgshaw/safe:latest",
            "",
            "hb__bad image:tag",
            "hb__safe:latest",
            "sb__bad\timage:tag",
            "sb__safe:latest",
            "alexgshaw/bad\x00image:tag",
            "hb__bad\x07image:tag",
            "sb__bad\x7fimage:tag",
            "unrelated/image:latest",
            "",
        ]
    )
    run = Mock(
        side_effect=[
            completed_docker(IMAGES_COMMAND, output),
            completed_docker(["docker", "rmi"]),
        ]
    )
    monkeypatch.setattr(cache.subprocess, "run", run)

    cache.clean(force=True)

    assert run.call_args_list == [
        call(
            IMAGES_COMMAND,
            capture_output=True,
            text=True,
            check=True,
            timeout=30,
        ),
        call(
            [
                "docker",
                "rmi",
                "-f",
                "alexgshaw/safe:latest",
                "hb__safe:latest",
                "sb__safe:latest",
            ],
            capture_output=True,
            text=True,
            check=True,
            timeout=60,
        ),
    ]


def test_clean_handles_docker_images_timeout(
    monkeypatch: pytest.MonkeyPatch, cache_dir: Path
) -> None:
    run = Mock(side_effect=subprocess.TimeoutExpired(IMAGES_COMMAND, timeout=30))
    monkeypatch.setattr(cache.subprocess, "run", run)

    cache.clean(force=True)

    assert run.call_args_list == [
        call(
            IMAGES_COMMAND,
            capture_output=True,
            text=True,
            check=True,
            timeout=30,
        )
    ]


def test_clean_handles_docker_rmi_timeout(
    monkeypatch: pytest.MonkeyPatch, cache_dir: Path
) -> None:
    remove_command = ["docker", "rmi", "-f", "hb__safe:latest"]
    run = Mock(
        side_effect=[
            completed_docker(IMAGES_COMMAND, "hb__safe:latest\n"),
            subprocess.TimeoutExpired(remove_command, timeout=60),
        ]
    )
    monkeypatch.setattr(cache.subprocess, "run", run)

    cache.clean(force=True)

    assert run.call_args_list == [
        call(
            IMAGES_COMMAND,
            capture_output=True,
            text=True,
            check=True,
            timeout=30,
        ),
        call(
            remove_command,
            capture_output=True,
            text=True,
            check=True,
            timeout=60,
        ),
    ]


def test_select_ls_remote_sha_skips_blank_and_malformed_lines() -> None:
    sha = "a" * 40
    output = f"\nmalformed header\n   \n{sha}\trefs/heads/main\n"

    assert select_ls_remote_sha(output, "main") == sha


@pytest.mark.parametrize("sha", ["A1" * 20, "B2" * 32], ids=["sha1", "sha256"])
def test_select_ls_remote_sha_accepts_valid_hex_sha_lengths(sha: str) -> None:
    assert select_ls_remote_sha(f"{sha}\tHEAD\n", "HEAD") == sha


@pytest.mark.parametrize(
    "invalid_sha",
    ["a" * 39, "a" * 41, "g" * 40, "b" * 63, "b" * 65, "a" * 40 + " "],
)
def test_select_ls_remote_sha_rejects_invalid_selected_sha(invalid_sha: str) -> None:
    with pytest.raises(ValueError):
        select_ls_remote_sha(f"{invalid_sha}\trefs/heads/main\n", "main")


@pytest.mark.parametrize("ref", ["", " ", "\t"])
def test_select_ls_remote_sha_rejects_empty_or_whitespace_ref(ref: str) -> None:
    with pytest.raises(ValueError):
        select_ls_remote_sha(f"{'a' * 40}\trefs/heads/main\n", ref)


def test_select_ls_remote_sha_prefers_exact_head_over_other_matches() -> None:
    review_sha = "a" * 40
    head_sha = "b" * 40
    output = (
        f"{review_sha}\trefs/for/main\n"
        f"{head_sha}\trefs/heads/main\n"
        f"{'c' * 40}\trefs/remotes/origin/main\n"
    )

    assert select_ls_remote_sha(output, "main") == head_sha
    assert select_ls_remote_sha(output, "refs/heads/main", exact=True) == head_sha


def test_select_ls_remote_sha_uses_non_review_suffix_match() -> None:
    output = f"{'a' * 40}\trefs/for/main\n{'b' * 40}\trefs/remotes/origin/main\n"

    assert select_ls_remote_sha(output, "main") == "b" * 40


def test_select_ls_remote_sha_exact_mode_rejects_suffix_only_match() -> None:
    output = f"{'a' * 40}\trefs/remotes/origin/main\n"

    with pytest.raises(ValueError):
        select_ls_remote_sha(output, "main", exact=True)


def test_select_ls_remote_sha_falls_back_to_first_valid_record() -> None:
    sha = "a" * 40
    output = f"warning: malformed header\n{sha}\trefs/for/main\n"

    assert select_ls_remote_sha(output, "main") == sha
