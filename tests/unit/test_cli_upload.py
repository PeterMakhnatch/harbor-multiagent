import io
import os
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest
from rich.console import Console

from harbor.cli.upload import _humanize_bytes, upload_command


class TestHumanizeBytes:
    def test_bytes(self) -> None:
        assert _humanize_bytes(0) == "0 B"
        assert _humanize_bytes(512) == "512 B"

    def test_kilobytes(self) -> None:
        assert _humanize_bytes(1024) == "1.0 KB"
        assert _humanize_bytes(1536) == "1.5 KB"

    def test_megabytes(self) -> None:
        assert _humanize_bytes(1024 * 1024) == "1.0 MB"

    def test_gigabytes(self) -> None:
        assert _humanize_bytes(1024**3) == "1.0 GB"

    def test_terabytes(self) -> None:
        assert _humanize_bytes(1024**4) == "1.0 TB"

    @pytest.mark.parametrize("value", [-1, True, False])
    def test_rejects_negative_and_boolean_counts(self, value: int) -> None:
        with pytest.raises(ValueError, match="non-negative"):
            _humanize_bytes(value)


class TestUploadCommandValidation:
    def test_errors_when_job_dir_missing_result_json(
        self, tmp_path: Path, capsys
    ) -> None:
        job_dir = tmp_path / "job"
        job_dir.mkdir()
        (job_dir / "config.json").write_text("{}")

        with pytest.raises(SystemExit) as exc:
            upload_command(job_dir)
        assert exc.value.code == 1
        captured = capsys.readouterr()
        assert "does not contain result.json" in captured.out

    def test_errors_when_job_dir_missing_config_json(
        self, tmp_path: Path, capsys
    ) -> None:
        job_dir = tmp_path / "job"
        job_dir.mkdir()
        (job_dir / "result.json").write_text("{}")

        with pytest.raises(SystemExit) as exc:
            upload_command(job_dir)
        assert exc.value.code == 1
        captured = capsys.readouterr()
        assert "does not contain config.json" in captured.out

    def test_errors_when_job_dir_does_not_exist(self, tmp_path: Path, capsys) -> None:
        job_dir = tmp_path / "missing"

        with pytest.raises(SystemExit) as exc:
            upload_command(job_dir)
        assert exc.value.code == 1
        captured = capsys.readouterr()
        assert "does not contain result.json" in captured.out

    @pytest.mark.parametrize("concurrency", [0, -1, True, False])
    def test_rejects_invalid_concurrency_before_async(
        self, tmp_path: Path, monkeypatch, concurrency: int
    ) -> None:
        run_async = MagicMock()
        monkeypatch.setattr("harbor.cli.utils.run_async", run_async)

        with pytest.raises(SystemExit) as exc:
            upload_command(_make_valid_job_dir(tmp_path), concurrency=concurrency)

        assert exc.value.code == 1
        run_async.assert_not_called()

    @pytest.mark.parametrize("option", ["org", "share_org", "share_user"])
    @pytest.mark.parametrize(
        "value",
        ["", "   ", "two names", "bad\x00name"],
        ids=["blank", "whitespace", "internal-space", "control"],
    )
    def test_rejects_invalid_identifiers_before_async(
        self, tmp_path: Path, monkeypatch, capsys, option: str, value: str
    ) -> None:
        run_async = MagicMock()
        monkeypatch.setattr("harbor.cli.utils.run_async", run_async)
        kwargs = {option: value if option == "org" else ["valid", value]}

        with pytest.raises(SystemExit) as exc:
            upload_command(_make_valid_job_dir(tmp_path), **kwargs)

        assert exc.value.code == 1
        expected_option = {
            "org": "--org",
            "share_org": "--share",
            "share_user": "--share-user",
        }
        assert expected_option[option] in capsys.readouterr().out
        run_async.assert_not_called()

    @pytest.mark.parametrize("metadata_name", ["result.json", "config.json"])
    @pytest.mark.parametrize("kind", ["directory", "fifo", "escaping-symlink"])
    def test_rejects_unsafe_job_metadata_before_async(
        self,
        tmp_path: Path,
        monkeypatch,
        metadata_name: str,
        kind: str,
    ) -> None:
        job_dir = _make_valid_job_dir(tmp_path)
        metadata = job_dir / metadata_name
        metadata.unlink()
        if kind == "directory":
            metadata.mkdir()
        elif kind == "fifo":
            if not hasattr(os, "mkfifo"):
                pytest.skip("os.mkfifo is unavailable")
            os.mkfifo(metadata)
        else:
            outside = tmp_path / f"outside-{metadata_name}"
            outside.write_text("{}")
            metadata.symlink_to(outside)
        run_async = MagicMock()
        monkeypatch.setattr("harbor.cli.utils.run_async", run_async)

        with pytest.raises(SystemExit) as exc:
            upload_command(job_dir)

        assert exc.value.code == 1
        run_async.assert_not_called()

    @pytest.mark.parametrize(
        "kind", ["directory", "fifo", "escaping-symlink", "broken-symlink"]
    )
    def test_rejects_unsafe_present_child_metadata_before_async(
        self, tmp_path: Path, monkeypatch, kind: str
    ) -> None:
        job_dir = _make_valid_job_dir(tmp_path)
        trial_dir = job_dir / "trial"
        trial_dir.mkdir()
        metadata = trial_dir / "result.json"
        if kind == "directory":
            metadata.mkdir()
        elif kind == "fifo":
            if not hasattr(os, "mkfifo"):
                pytest.skip("os.mkfifo is unavailable")
            os.mkfifo(metadata)
        elif kind == "escaping-symlink":
            outside = tmp_path / "outside-result.json"
            outside.write_text("{}")
            metadata.symlink_to(outside)
        else:
            metadata.symlink_to("missing-result.json")
        run_async = MagicMock()
        monkeypatch.setattr("harbor.cli.utils.run_async", run_async)

        with pytest.raises(SystemExit) as exc:
            upload_command(job_dir)

        assert exc.value.code == 1
        run_async.assert_not_called()

    def test_allows_regular_metadata_links_within_job_dir(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        job_dir = _make_valid_job_dir(tmp_path)
        for name in ("result.json", "config.json"):
            metadata = job_dir / name
            target = job_dir / f"stored-{name}"
            metadata.rename(target)
            metadata.symlink_to(target.name)
        trial_dir = job_dir / "trial"
        trial_dir.mkdir()
        (trial_dir / "stored-result.json").write_text("{}")
        (trial_dir / "result.json").symlink_to("stored-result.json")
        run_async = MagicMock(side_effect=lambda coroutine: coroutine.close())
        monkeypatch.setattr("harbor.cli.utils.run_async", run_async)

        upload_command(job_dir)

        run_async.assert_called_once()

    def test_metadata_iteration_errors_exit_cleanly_before_async(
        self, tmp_path: Path, monkeypatch, capsys
    ) -> None:
        job_dir = _make_valid_job_dir(tmp_path)
        monkeypatch.setattr(
            Path, "iterdir", MagicMock(side_effect=PermissionError("denied"))
        )
        run_async = MagicMock()
        monkeypatch.setattr("harbor.cli.utils.run_async", run_async)

        with pytest.raises(SystemExit) as exc:
            upload_command(job_dir)

        assert exc.value.code == 1
        assert "could not inspect job metadata" in capsys.readouterr().out
        run_async.assert_not_called()


def _make_valid_job_dir(tmp_path: Path) -> Path:
    """Minimal job dir that passes upload_command's existence checks."""
    job_dir = tmp_path / "job"
    job_dir.mkdir()
    (job_dir / "config.json").write_text("{}")
    (job_dir / "result.json").write_text("{}")
    return job_dir


def _patched_uploader(monkeypatch, *, upload_result: MagicMock) -> MagicMock:
    """Monkeypatch `Uploader` inside `harbor.cli.upload` to a mock returning `upload_result`.

    Returns the mock Uploader *instance* so tests can assert on `.upload_job`.
    """
    instance = MagicMock()
    credential = MagicMock()
    monkeypatch.setattr("harbor.api.client.require_api_credential", credential)
    instance.credential = credential
    instance.upload_job = AsyncMock(return_value=upload_result)

    uploader_cls = MagicMock(return_value=instance)
    monkeypatch.setattr("harbor.upload.uploader.Uploader", uploader_cls)
    return instance


class TestUploadCommandVisibility:
    def test_no_flag_forwards_none(self, tmp_path: Path, monkeypatch) -> None:
        result = MagicMock()
        result.visibility = "private"
        result.job_already_existed = False
        result.trial_results = []
        result.n_trials_uploaded = 0
        result.n_trials_skipped = 0
        result.n_trials_failed = 0
        result.total_time_sec = 0.0
        instance = _patched_uploader(monkeypatch, upload_result=result)

        job_dir = _make_valid_job_dir(tmp_path)
        upload_command(job_dir)

        instance.upload_job.assert_awaited_once()
        # No flag set — the CLI forwards `None`, letting the Uploader decide
        # (default private on new, no-op on existing).
        assert instance.upload_job.await_args.kwargs["visibility"] is None

    def test_public_flag_propagates(self, tmp_path: Path, monkeypatch) -> None:
        result = MagicMock()
        result.visibility = "public"
        result.job_already_existed = False
        result.trial_results = []
        result.n_trials_uploaded = 0
        result.n_trials_skipped = 0
        result.n_trials_failed = 0
        result.total_time_sec = 0.0
        instance = _patched_uploader(monkeypatch, upload_result=result)

        job_dir = _make_valid_job_dir(tmp_path)
        upload_command(job_dir, public=True)

        assert instance.upload_job.await_args.kwargs["visibility"] == "public"

    def test_private_flag_propagates(self, tmp_path: Path, monkeypatch) -> None:
        result = MagicMock()
        result.visibility = "private"
        result.job_already_existed = False
        result.trial_results = []
        result.n_trials_uploaded = 0
        result.n_trials_skipped = 0
        result.n_trials_failed = 0
        result.total_time_sec = 0.0
        instance = _patched_uploader(monkeypatch, upload_result=result)

        job_dir = _make_valid_job_dir(tmp_path)
        upload_command(job_dir, public=False)

        assert instance.upload_job.await_args.kwargs["visibility"] == "private"

    def test_share_flags_propagate(self, tmp_path: Path, monkeypatch) -> None:
        result = MagicMock()
        result.visibility = "private"
        result.shared_orgs = ["research"]
        result.shared_users = ["alex"]
        result.job_already_existed = False
        result.trial_results = []
        result.n_trials_uploaded = 0
        result.n_trials_skipped = 0
        result.n_trials_failed = 0
        result.total_time_sec = 0.0
        instance = _patched_uploader(monkeypatch, upload_result=result)

        job_dir = _make_valid_job_dir(tmp_path)
        upload_command(
            job_dir,
            share_org=["research"],
            share_user=["alex"],
            yes=True,
        )

        kwargs = instance.upload_job.await_args.kwargs
        assert kwargs["share_orgs"] == ["research"]
        assert kwargs["share_users"] == ["alex"]
        assert kwargs["confirm_non_member_orgs"] is True

    def test_summary_prints_visibility(
        self, tmp_path: Path, monkeypatch, capsys
    ) -> None:
        result = MagicMock()
        result.visibility = "public"
        result.job_already_existed = False
        result.trial_results = []
        result.n_trials_uploaded = 3
        result.n_trials_skipped = 0
        result.n_trials_failed = 0
        result.total_time_sec = 1.23
        _patched_uploader(monkeypatch, upload_result=result)

        job_dir = _make_valid_job_dir(tmp_path)
        upload_command(job_dir, public=True)

        captured = capsys.readouterr().out
        assert "visibility: public" in captured

    def test_warns_when_job_already_existed_no_flag(
        self, tmp_path: Path, monkeypatch, capsys
    ) -> None:
        """Re-upload without a flag → note that trial data + visibility
        were left as-is on the server."""
        result = MagicMock()
        result.visibility = "public"
        result.job_already_existed = True
        result.trial_results = []
        result.n_trials_uploaded = 0
        result.n_trials_skipped = 0
        result.n_trials_failed = 0
        result.total_time_sec = 0.1
        _patched_uploader(monkeypatch, upload_result=result)

        job_dir = _make_valid_job_dir(tmp_path)
        upload_command(job_dir)  # no flag

        captured = capsys.readouterr().out
        assert "job already existed" in captured
        assert "unchanged" in captured

    def test_warns_when_job_already_existed_with_flag(
        self, tmp_path: Path, monkeypatch, capsys
    ) -> None:
        """Re-upload with --public → note that visibility WAS updated."""
        result = MagicMock()
        result.visibility = "public"
        result.job_already_existed = True
        result.trial_results = []
        result.n_trials_uploaded = 0
        result.n_trials_skipped = 0
        result.n_trials_failed = 0
        result.total_time_sec = 0.1
        _patched_uploader(monkeypatch, upload_result=result)

        job_dir = _make_valid_job_dir(tmp_path)
        upload_command(job_dir, public=True)

        captured = capsys.readouterr().out
        assert "job already existed" in captured
        assert "visibility set to public" in captured

    def test_prints_share_url(self, tmp_path: Path, monkeypatch, capsys) -> None:
        """The summary should include the full viewer URL for the uploaded job."""
        from harbor.constants import HARBOR_VIEWER_JOBS_URL

        result = MagicMock()
        result.visibility = "public"
        result.job_id = "abc123-def"
        result.job_already_existed = False
        result.trial_results = []
        result.n_trials_uploaded = 0
        result.n_trials_skipped = 0
        result.n_trials_failed = 0
        result.total_time_sec = 0.0
        _patched_uploader(monkeypatch, upload_result=result)

        job_dir = _make_valid_job_dir(tmp_path)
        upload_command(job_dir, public=True)

        captured = capsys.readouterr().out
        assert f"{HARBOR_VIEWER_JOBS_URL}/abc123-def" in captured

    def test_private_upload_nudges_to_share(
        self, tmp_path: Path, monkeypatch, capsys
    ) -> None:
        """A private upload should tell the user how to share."""
        result = MagicMock()
        result.visibility = "private"
        result.job_id = "xyz"
        result.job_already_existed = False
        result.trial_results = []
        result.n_trials_uploaded = 0
        result.n_trials_skipped = 0
        result.n_trials_failed = 0
        result.total_time_sec = 0.0
        _patched_uploader(monkeypatch, upload_result=result)

        job_dir = _make_valid_job_dir(tmp_path)
        upload_command(job_dir, public=False)

        captured = capsys.readouterr().out
        assert "Only you can see this job" in captured
        assert "--public" in captured


class TestUploadCommandRichEscaping:
    def test_escapes_rich_fields_but_not_plain_echo_errors(
        self, tmp_path: Path, monkeypatch, capsys
    ) -> None:
        rendered = io.StringIO()
        monkeypatch.setattr(
            "rich.console.Console", lambda: Console(file=rendered, width=240)
        )

        trial = MagicMock()
        trial.trial_name = "[bold]trial[/bold]"
        trial.task_name = "[italic]task[/italic]"
        trial.reward = 1
        trial.archive_size_bytes = 0
        trial.upload_time_sec = 0.0
        trial.error = "[red]boom[/red]"
        trial.skipped = False
        result = MagicMock()
        result.visibility = "private"
        result.job_id = "job-1"
        result.job_already_existed = False
        result.shared_orgs = []
        result.shared_users = []
        result.trial_results = [trial]
        result.n_trials_uploaded = 0
        result.n_trials_skipped = 0
        result.n_trials_failed = 0
        result.total_time_sec = 0.0
        instance = _patched_uploader(monkeypatch, upload_result=result)

        async def upload_with_progress(*args, **kwargs):
            kwargs["on_trial_start"](trial)
            return result

        instance.upload_job.side_effect = upload_with_progress
        upload_command(_make_valid_job_dir(tmp_path))

        assert "[bold]trial[/bold]: uploading..." in rendered.getvalue()
        assert "[bold]trial[/bold]" in rendered.getvalue()
        assert "[italic]task[/italic]" in rendered.getvalue()
        plain_output = capsys.readouterr().out
        assert "  [bold]trial[/bold]: [red]boom[/red]" in plain_output
        assert "\\[bold]" not in plain_output


class TestUploadCommandExitCode:
    def test_exits_nonzero_when_trial_uploads_fail(
        self, tmp_path: Path, monkeypatch, capsys
    ) -> None:
        """Partial trial failures must fail the CLI so callers can retry."""
        failed = MagicMock()
        failed.trial_name = "trial-1"
        failed.task_name = "task-1"
        failed.reward = None
        failed.archive_size_bytes = 0
        failed.upload_time_sec = 0.0
        failed.error = "RuntimeError: boom"
        failed.skipped = False

        result = MagicMock()
        result.visibility = "private"
        result.job_id = "job-1"
        result.job_already_existed = False
        result.shared_orgs = []
        result.shared_users = []
        result.trial_results = [failed]
        result.n_trials_uploaded = 2110
        result.n_trials_skipped = 0
        result.n_trials_failed = 282
        result.total_time_sec = 12.0
        _patched_uploader(monkeypatch, upload_result=result)

        job_dir = _make_valid_job_dir(tmp_path)
        with pytest.raises(SystemExit) as exc:
            upload_command(job_dir)

        assert exc.value.code == 1
        captured = capsys.readouterr().out
        assert "failed 282" in captured
        assert "trial-1: RuntimeError: boom" in captured

    def test_exits_zero_when_all_trials_succeed(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        result = MagicMock()
        result.visibility = "private"
        result.job_id = "job-1"
        result.job_already_existed = False
        result.shared_orgs = []
        result.shared_users = []
        result.trial_results = []
        result.n_trials_uploaded = 3
        result.n_trials_skipped = 0
        result.n_trials_failed = 0
        result.total_time_sec = 1.0
        _patched_uploader(monkeypatch, upload_result=result)

        job_dir = _make_valid_job_dir(tmp_path)
        upload_command(job_dir)  # should not raise
