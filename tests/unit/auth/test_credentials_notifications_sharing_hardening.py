from __future__ import annotations

import json
import math
import os
import shlex
import stat
import subprocess
import sys
from pathlib import Path

import pytest

from harbor.auth.credentials import (
    atomic_write_json,
    parse_key_id,
    read_stored_credentials,
)
from harbor.cli import notifications
from harbor.cli.job_sharing import normalize_share_values, retry_share_flags

VALID_KEY = "sk-harbor-ABC123def456_secret"
CREDENTIALS_CAP = 1024 * 1024
NOTIFICATIONS_CAP = 256 * 1024

requires_fifo = pytest.mark.skipif(
    sys.platform == "win32" or not hasattr(os, "mkfifo"),
    reason="FIFOs are not supported",
)
requires_symlink = pytest.mark.skipif(
    sys.platform == "win32" or not hasattr(os, "symlink"),
    reason="symlink creation is not supported",
)


def _padded_json(data: object, size: int) -> bytes:
    encoded = json.dumps(data).encode()
    assert len(encoded) <= size
    return encoded + b" " * (size - len(encoded))


class TestCredentialFileHardening:
    @pytest.mark.parametrize(
        ("size", "accepted"),
        [(CREDENTIALS_CAP, True), (CREDENTIALS_CAP + 1, False)],
        ids=["at-cap", "one-byte-over-cap"],
    )
    def test_credentials_size_boundary(
        self, tmp_path: Path, size: int, accepted: bool
    ) -> None:
        path = tmp_path / "credentials.json"
        path.write_bytes(_padded_json({"api_key": VALID_KEY}, size))

        stored = read_stored_credentials(path)

        assert (stored is not None) == accepted
        if stored is not None:
            assert stored.api_key == VALID_KEY

    @pytest.mark.parametrize(
        "contents",
        [b"\xff\xfe", b"[" * 2_000 + b"0" + b"]" * 2_000],
        ids=["corrupt-utf8", "deep-json"],
    )
    def test_credentials_malformed_files_return_none(
        self, tmp_path: Path, contents: bytes
    ) -> None:
        path = tmp_path / "credentials.json"
        path.write_bytes(contents)
        assert read_stored_credentials(path) is None

    def test_credentials_directory_returns_none(self, tmp_path: Path) -> None:
        assert read_stored_credentials(tmp_path) is None

    @requires_symlink
    @pytest.mark.parametrize(
        "without_nofollow", [False, True], ids=["native", "fallback"]
    )
    def test_credentials_symlink_is_not_followed(
        self, tmp_path: Path, monkeypatch, without_nofollow: bool
    ) -> None:
        if without_nofollow:
            monkeypatch.delattr(os, "O_NOFOLLOW", raising=False)
            regular = tmp_path / "regular.json"
            regular.write_text(json.dumps({"api_key": VALID_KEY}))
            assert read_stored_credentials(regular) is not None
        target = tmp_path / "target.json"
        target.write_text(json.dumps({"api_key": VALID_KEY}))
        path = tmp_path / "credentials.json"
        path.symlink_to(target)
        assert read_stored_credentials(path) is None

    @pytest.mark.parametrize(
        "key",
        [
            " sk-harbor-ABC123def456_secret",
            "\u2003sk-harbor-ABC123def456_secret",
            "sk-harbor-ABC 123def456_secret",
            "sk-harbor-ABC123def456_sec\tret",
            "sk-harbor-ABC123def456_secret\n",
            "sk-harbor-ABC123def456_sec\x00ret",
            "sk-harbor-ABC123def456_secret\x1f",
            "sk-harbor-ABC123def456_secret\x7f",
            "sk-harbor-ABC123def456_sec\u00a0ret",
        ],
    )
    def test_keys_reject_whitespace_and_controls_anywhere(
        self, tmp_path: Path, key: str
    ) -> None:
        path = tmp_path / "credentials.json"
        path.write_text(json.dumps({"api_key": key}))
        assert read_stored_credentials(path) is None
        assert parse_key_id(key) is None


class TestCredentialAtomicWrites:
    @pytest.mark.parametrize("value", [math.nan, math.inf, -math.inf])
    def test_non_finite_json_is_rejected_without_replacing_data(
        self, tmp_path: Path, value: float
    ) -> None:
        path = tmp_path / "credentials.json"
        original = b'{"before": true}'
        path.write_bytes(original)

        with pytest.raises(ValueError):
            atomic_write_json(path, {"value": value})

        assert path.read_bytes() == original
        assert list(tmp_path.iterdir()) == [path]

    @pytest.mark.skipif(
        sys.platform == "win32" or not hasattr(os, "fchmod"),
        reason="POSIX permission bits are not supported",
    )
    def test_atomic_write_restores_owner_only_mode(self, tmp_path: Path) -> None:
        path = tmp_path / "credentials.json"
        path.write_text("old")
        path.chmod(0o644)

        atomic_write_json(path, {"api_key": VALID_KEY})

        assert stat.S_IMODE(path.stat().st_mode) == 0o600
        assert json.loads(path.read_text()) == {"api_key": VALID_KEY}


class TestNotificationHardening:
    @pytest.fixture
    def notifications_path(self, tmp_path: Path, monkeypatch) -> Path:
        path = tmp_path / "notifications.json"
        monkeypatch.setattr(notifications, "NOTIFICATIONS_PATH", path)
        return path

    @pytest.mark.parametrize(
        ("size", "accepted"),
        [(NOTIFICATIONS_CAP, True), (NOTIFICATIONS_CAP + 1, False)],
        ids=["at-cap", "one-byte-over-cap"],
    )
    def test_notifications_size_boundary(
        self, notifications_path: Path, size: int, accepted: bool
    ) -> None:
        notifications_path.write_bytes(_padded_json({"seen": ["hint"]}, size))
        assert notifications.has_seen_notification("hint") is accepted

    @pytest.mark.parametrize(
        "contents",
        [b"{", b"\xff\xfe", b"[" * 2_000 + b"0" + b"]" * 2_000],
        ids=["malformed-json", "corrupt-utf8", "deep-json"],
    )
    def test_invalid_notifications_are_unseen_and_recoverable(
        self, notifications_path: Path, contents: bytes
    ) -> None:
        notifications_path.write_bytes(contents)
        assert not notifications.has_seen_notification("hint")

        notifications.mark_notification_seen("hint")

        assert json.loads(notifications_path.read_text()) == {"seen": ["hint"]}

    @pytest.mark.parametrize(
        "data",
        [None, [], "value", {"seen": None}, {"seen": {}}, {"seen": "hint"}],
    )
    def test_non_object_and_malformed_seen_are_recoverable(
        self, notifications_path: Path, data: object
    ) -> None:
        notifications_path.write_text(json.dumps(data))
        assert not notifications.has_seen_notification("hint")

        notifications.mark_notification_seen("hint")

        assert json.loads(notifications_path.read_text()) == {"seen": ["hint"]}

    @requires_symlink
    def test_notification_symlink_is_preserved_and_not_modified(
        self, notifications_path: Path, tmp_path: Path
    ) -> None:
        target = tmp_path / "target.json"
        original = json.dumps({"seen": ["old"]})
        target.write_text(original)
        notifications_path.symlink_to(target)

        assert not notifications.has_seen_notification("old")
        assert not notifications.has_seen_notification("new")
        notifications.mark_notification_seen("new")

        assert notifications_path.is_symlink()
        assert target.read_text() == original

    def test_mark_seen_atomically_replaces_file(self, notifications_path: Path) -> None:
        original = b'{"seen": ["old"]}'
        notifications_path.write_bytes(original)
        original_link = notifications_path.with_name("original.json")
        if not hasattr(os, "link"):
            pytest.skip("hard links are not supported")
        try:
            os.link(notifications_path, original_link)
        except OSError:
            pytest.skip("hard links are not supported")

        notifications.mark_notification_seen("new")

        assert original_link.read_bytes() == original
        assert json.loads(notifications_path.read_text()) == {"seen": ["old", "new"]}

    def test_failed_replace_preserves_data_and_cleans_sibling_temp(
        self, notifications_path: Path, monkeypatch
    ) -> None:
        original = b'{"seen": ["old"]}'
        notifications_path.write_bytes(original)
        before = set(notifications_path.parent.iterdir())

        def fail_replace(source: str | Path, target: str | Path) -> None:
            raise OSError("replace failed")

        monkeypatch.setattr(os, "replace", fail_replace)
        notifications.mark_notification_seen("new")

        assert notifications_path.read_bytes() == original
        assert set(notifications_path.parent.iterdir()) == before


@requires_fifo
def test_credentials_and_notifications_fifo_reads_are_bounded(
    tmp_path: Path,
) -> None:
    path = tmp_path / "input.json"
    os.mkfifo(path)
    script = """
import sys
from pathlib import Path
from harbor.auth.credentials import read_stored_credentials
from harbor.cli import notifications
path = Path(sys.argv[1])
assert read_stored_credentials(path) is None
notifications.NOTIFICATIONS_PATH = path
assert notifications.has_seen_notification("hint") is False
"""
    result = subprocess.run(
        [sys.executable, "-c", script, str(path)],
        env={**os.environ, "PYTHONPATH": os.pathsep.join(sys.path)},
        capture_output=True,
        text=True,
        timeout=5,
        check=False,
    )
    assert result.returncode == 0, result.stderr


class TestSharingHardening:
    @pytest.mark.parametrize(
        "value",
        ["\n", " \t ", "\x00 ", "\x1f\t", "\x7f ", "my-org\x00", "my\norg"],
    )
    def test_ascii_controls_are_rejected_before_stripping(self, value: str) -> None:
        with pytest.raises(ValueError):
            normalize_share_values([value])

    def test_retry_flags_round_trip_and_quote_shell_punctuation(self) -> None:
        flags = retry_share_flags(
            share_orgs=["my-org", "org with spaces", "org;shell"],
            share_users=["alice", "user$name"],
            yes=True,
        )

        assert shlex.split(flags) == [
            "--share",
            "my-org",
            "--share",
            "org with spaces",
            "--share",
            "org;shell",
            "--share-user",
            "alice",
            "--share-user",
            "user$name",
            "--yes",
        ]
        assert " --share 'org;shell'" in flags
        assert " --share-user 'user$name'" in flags

    def test_retry_flags_leave_ordinary_slugs_unquoted(self) -> None:
        flags = retry_share_flags(
            share_orgs=["my-org"], share_users=["alice_123"], yes=False
        )
        assert flags == " --share my-org --share-user alice_123"
