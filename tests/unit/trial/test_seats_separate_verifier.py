import shutil
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest

from harbor.environments.base import ExecResult
from harbor.models.task.artifacts import validate_artifact_entries
from harbor.models.task.config import ArtifactConfig
from harbor.models.verifier.result import VerifierResult
from harbor.trial.trial import Trial
from tests.unit.test_trial_verifier_artifact_transfer import _make_env
from tests.unit.trial.test_seats import (
    EVENTS,
    _config,
    _participant,
    _seats_trial,
    _task_dir,
    index,
    note,
)


def _verifier_env(fs, fail_clear):
    def local(path):
        return fs / Path(path).relative_to("/")

    def prepare(dirs, *, chmod, clear=False):
        for path in map(local, dirs):
            if clear and path == fs / "logs/seats" and fail_clear:
                return ExecResult(return_code=1)
            if clear and path.exists():
                shutil.rmtree(path)
            path.mkdir(parents=True, exist_ok=True)

    target = _make_env(mounted=True)
    target.start.side_effect = lambda **_: note("verifier-start")
    target.ensure_dirs.side_effect = prepare
    target.empty_dirs.side_effect = lambda dirs, *, chmod: prepare(
        dirs, chmod=chmod, clear=True
    )
    target.upload_file.side_effect = lambda source_path, target_path: shutil.copyfile(
        source_path, local(target_path)
    )
    target.upload_dir.side_effect = lambda source_dir, target_dir: shutil.copytree(
        source_dir, local(target_dir), dirs_exist_ok=True
    )
    return target


@pytest.mark.parametrize("fail_clear", [False, True], ids=["clean", "clear-failed"])
async def test_separate_verifier_receives_seat_evidence(
    tmp_path, monkeypatch, fail_clear
):
    task_dir = _task_dir(
        tmp_path,
        extra="[verifier]\nenvironment_mode = 'separate'\n"
        "[verifier.environment]\nnetwork_mode = 'no-network'",
    )
    seats = ("maya", "raj", "lee")
    artifacts = [ArtifactConfig(source="/work/out.txt", service=s) for s in seats]
    artifacts[-1].destination = "renamed.txt"
    artifacts.append(
        ArtifactConfig(
            source="/work/skipped.txt", service="maya", destination="renamed.txt"
        )
    )
    artifacts.append(ArtifactConfig(source="/logs/artifacts", exclude=["*.tmp"]))
    trial = await _seats_trial(
        _config(task_dir, *map(_participant, seats), artifacts=artifacts)
    )
    project = trial.agent_environment

    def collect_file(source_path, target_path, service):
        note("collect", service)
        Path(target_path).write_text(service)

    def collect_logs(source_dir, target_dir, service):
        (Path(target_dir) / "log.txt").write_text(service)

    project.service_is_dir = AsyncMock(
        side_effect=lambda path, **_: path == "/logs/artifacts"
    )
    project.service_download_file = AsyncMock(side_effect=collect_file)
    project.service_download_dir = AsyncMock(side_effect=collect_logs)
    project.service_download_dir_with_exclusions = AsyncMock()
    fs = tmp_path / "verifier"
    target = _verifier_env(fs, fail_clear)
    stale = fs / "logs/seats/stale"
    stale.parent.mkdir(parents=True)
    stale.touch()

    monkeypatch.setattr(
        "harbor.trial.trial.EnvironmentFactory.create_environment_from_config",
        lambda **_: target,
    )

    def grade():
        assert not stale.exists()
        assert not (fs / "logs/artifacts/seats/maya/work/skipped.txt").exists()
        for seat in seats:
            assert (fs / f"logs/seats/{seat}/agent/log.txt").read_text() == seat
            assert (
                fs / f"logs/artifacts/seats/{seat}/work/out.txt"
            ).read_text() == seat
        return VerifierResult(rewards={"maya": 1})

    verifier = MagicMock(verify=AsyncMock(side_effect=grade))
    monkeypatch.setattr(
        "harbor.trial.trial.VerifierFactory.create_verifier_from_config",
        lambda *a, **kw: verifier,
    )
    result = await trial.run()
    target.empty_dirs.assert_any_await(["/logs/seats"], chmod=False)

    if fail_clear:
        assert result.exception_info is not None
        assert (
            "Could not clear verifier seat logs"
            in result.exception_info.exception_message
        )
        verifier.verify.assert_not_awaited()
        return
    assert result.exception_info is None
    assert result.verifier_result == VerifierResult(rewards={"maya": 1})
    assert index("stop") < index("verifier-start")
    for seat in seats:
        assert index("compose", "stop", "main") < index("collect", seat) < index("stop")
    assert not any(e[-1] == "main:/logs/seats" for e in EVENTS)
    assert (trial.paths.artifacts_dir / "renamed.txt").read_text() == "lee"
    assert not (trial.paths.artifacts_dir / "seats/lee").exists()


@pytest.mark.parametrize(
    "extra",
    [
        "network_mode = 'no-network'\n[verifier]\nenvironment_mode = 'separate'",
        "[environment]\nnetwork_mode = 'no-network'\n[verifier]\nenvironment_mode = 'separate'",
        "[verifier]\nnetwork_mode = 'no-network'\nenvironment_mode = 'shared'",
    ],
)
async def test_network_restriction_still_applies_in_agent_environment(tmp_path, extra):
    config = _config(
        _task_dir(tmp_path, extra=extra), *map(_participant, ("maya", "raj", "lee"))
    )
    with pytest.raises(ValueError, match="only public network_mode"):
        await Trial.create(config)


def test_collisions_use_the_collected_seat_path():
    entries = [ArtifactConfig(source="/work", service=s) for s in ("maya", "raj", "db")]
    entries.append(ArtifactConfig(source="/other", destination="seats/maya/work"))
    (collision,) = validate_artifact_entries(
        entries, convention_source="/logs/artifacts", seat_services=("maya", "raj")
    )
    assert (collision.first, collision.second) == (entries[0], entries[-1])
    assert "seats/maya/work" in collision.describe()
