import json
from pathlib import Path

import pytest

from harbor.analyze.analyzer import (
    MULTI_AGENT_RUBRIC_PATH,
    PROMPTS_DIR,
    TrialArtifactLayout,
    _get_trial_dirs,
    assemble_analyze_task,
    discover_trial_artifacts,
)
from harbor.analyze.models import build_analyze_response_model, load_rubric
from harbor.models.agent.context import AgentContext
from harbor.models.task.id import LocalTaskId
from harbor.models.trial.config import TaskConfig, TrialConfig
from harbor.models.trial.result import AgentInfo, TrialResult

DEFAULT_TEMPLATE = (PROMPTS_DIR / "analyze.txt").read_text()


def _write(path: Path, text: str = "{}") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return path


def _trial(tmp_path: Path, result: object = None, name: str = "trial__abc") -> Path:
    trial_dir = tmp_path / name
    _write(trial_dir / "trial.log", "")
    _write(trial_dir / "result.json", json.dumps(result or {"task_name": "test"}))
    return trial_dir


def _seats_trial(tmp_path: Path) -> Path:
    trial_dir = _trial(
        tmp_path,
        {
            "seat_results": [
                {"seat": "bob", "under_test": False},
                {"seat": "alice", "under_test": True},
                {"seat": "carol", "under_test": False},
            ]
        },
    )
    _write(trial_dir / "seats" / "alice" / "trajectory.json")
    _write(trial_dir / "seats" / "bob" / "agent" / "trajectory.json")
    return trial_dir


def _agent_system_trial(tmp_path: Path) -> Path:
    trial_dir = _trial(
        tmp_path,
        {
            "system_info": {"type": "team"},
            "system_result": {"agents": {"lead": {}, "coder-1": {}}},
        },
    )
    _write(trial_dir / "agent" / "trajectory.json")
    _write(trial_dir / "agent" / "lead" / "trajectory.json")
    _write(trial_dir / "agent" / "coder-1" / "trajectory.json")
    _write(trial_dir / "agent" / "sessions" / "log.txt", "not a seat")
    for stream in ("commands", "messages", "posts"):
        _write(trial_dir / "system" / "coordkit" / f"{stream}.jsonl", "")
    _write(trial_dir / "system" / "coordkit" / "state.db", "")
    _write(trial_dir / "system" / "vcs" / "repos" / "app" / "commits.jsonl", "")
    _write(trial_dir / "system" / "grading" / "step-1" / "coder-1" / "reward.json")
    _write(trial_dir / "system" / "grading" / "step-1" / "coder-1" / "events.jsonl")
    _write(trial_dir / "system" / "snapshots" / "t0" / "state.jsonl", "")
    return trial_dir


def _assemble(
    tmp_path: Path,
    trial_dir: Path,
    task_dir: Path | None = None,
    template: str = DEFAULT_TEMPLATE,
) -> Path:
    rubric = load_rubric(MULTI_AGENT_RUBRIC_PATH)
    return assemble_analyze_task(
        trial_dir=trial_dir,
        task_dir=task_dir,
        rubric=rubric,
        template=template,
        output_schema=build_analyze_response_model(rubric).model_json_schema(),
        dest=tmp_path / "work" / "analyze-task",
    )


class TestDiscoverSeatsTrial:
    @pytest.mark.unit
    def test_seats_and_trajectories(self, tmp_path):
        layout = discover_trial_artifacts(_seats_trial(tmp_path))

        assert layout == TrialArtifactLayout(
            is_multi_agent=True,
            seats=("alice", "bob", "carol"),
            seat_trajectories={
                "alice": "seats/alice/trajectory.json",
                "bob": "seats/bob/agent/trajectory.json",
            },
            service_streams=(),
            grading_paths=(),
            has_root_trajectory=False,
            has_verifier_stdout=False,
            has_exception=False,
        )
        assert list(layout.seat_trajectories) == ["alice", "bob"]

    @pytest.mark.unit
    @pytest.mark.parametrize("result_text", ["{not json", "[1, 2]", '"text"', ""])
    def test_malformed_result_json_falls_back_to_disk(self, tmp_path, result_text):
        trial_dir = _seats_trial(tmp_path)
        (trial_dir / "result.json").write_text(result_text)

        layout = discover_trial_artifacts(trial_dir)

        assert layout.seats == ("alice", "bob")
        assert layout.is_multi_agent is True

    @pytest.mark.unit
    def test_missing_result_json_and_missing_dir(self, tmp_path):
        trial_dir = _seats_trial(tmp_path)
        (trial_dir / "result.json").unlink()

        assert discover_trial_artifacts(trial_dir).seats == ("alice", "bob")
        assert discover_trial_artifacts(tmp_path / "nope").is_multi_agent is False

    @pytest.mark.unit
    def test_declared_trajectory_path_wins_when_safe(self, tmp_path):
        trial_dir = _trial(
            tmp_path,
            {
                "seat_results": [
                    {"seat": "alice", "trajectory_path": "custom/alice.json"},
                    {"seat": "bob", "trajectory_path": "../outside.json"},
                    {"seat": "carol", "trajectory_path": str(tmp_path / "abs.json")},
                    {"seat": "../evil"},
                    {"seat": "line\nbreak"},
                ]
            },
        )
        _write(trial_dir / "custom" / "alice.json")
        _write(trial_dir / "seats" / "alice" / "trajectory.json")
        _write(trial_dir / "seats" / "bob" / "trajectory.json")
        _write(tmp_path / "outside.json")
        _write(tmp_path / "abs.json")

        layout = discover_trial_artifacts(trial_dir)

        assert layout.seats == ("alice", "bob", "carol")
        assert layout.seat_trajectories == {
            "alice": "custom/alice.json",
            "bob": "seats/bob/trajectory.json",
        }

    @pytest.mark.unit
    def test_symlinks_escaping_trial_dir_are_ignored(self, tmp_path):
        trial_dir = _seats_trial(tmp_path)
        outside = tmp_path / "outside"
        _write(outside / "trajectory.json")
        _write(outside / "messages.jsonl", "")
        _write(outside / "reward.json")
        (trial_dir / "seats" / "carol").symlink_to(outside, target_is_directory=True)
        (trial_dir / "seats" / "bob" / "agent" / "trajectory.json").unlink()
        (trial_dir / "seats" / "bob" / "agent" / "trajectory.json").symlink_to(
            outside / "trajectory.json"
        )
        (trial_dir / "system").mkdir()
        (trial_dir / "system" / "coordkit").symlink_to(
            outside, target_is_directory=True
        )
        (trial_dir / "system" / "grading").symlink_to(outside, target_is_directory=True)
        (trial_dir / "exception.txt").symlink_to(outside / "reward.json")

        layout = discover_trial_artifacts(trial_dir)

        assert layout.seat_trajectories == {"alice": "seats/alice/trajectory.json"}
        assert layout.service_streams == ()
        assert layout.grading_paths == ()
        assert layout.has_exception is False

    @pytest.mark.unit
    def test_symlink_inside_trial_dir_is_followed(self, tmp_path):
        trial_dir = _seats_trial(tmp_path)
        (trial_dir / "seats" / "carol").mkdir()
        (trial_dir / "seats" / "carol" / "trajectory.json").symlink_to(
            trial_dir / "seats" / "alice" / "trajectory.json"
        )

        layout = discover_trial_artifacts(trial_dir)

        assert layout.seat_trajectories["carol"] == "seats/carol/trajectory.json"


class TestDiscoverAgentSystemTrial:
    @pytest.mark.unit
    def test_agents_streams_and_grading(self, tmp_path):
        layout = discover_trial_artifacts(_agent_system_trial(tmp_path))

        assert layout.is_multi_agent is True
        assert layout.seats == ("coder-1", "lead")
        assert layout.seat_trajectories == {
            "coder-1": "agent/coder-1/trajectory.json",
            "lead": "agent/lead/trajectory.json",
        }
        assert layout.service_streams == (
            "system/coordkit/commands.jsonl",
            "system/coordkit/messages.jsonl",
            "system/coordkit/posts.jsonl",
            "system/vcs/repos/app/commits.jsonl",
        )
        assert layout.grading_paths == ("system/grading/step-1/coder-1/reward.json",)
        assert layout.has_root_trajectory is True

    @pytest.mark.unit
    @pytest.mark.parametrize(
        "agents",
        [
            ["lead", "coder-1", "idle"],
            [{"name": "lead"}, {"name": "coder-1"}, {"name": "idle"}, 7, None],
            {"lead": None, "coder-1": {}, "idle": "x"},
        ],
    )
    def test_declared_agent_shapes(self, tmp_path, agents):
        trial_dir = _agent_system_trial(tmp_path)
        (trial_dir / "result.json").write_text(
            json.dumps({"system_info": {"agents": agents}, "system_result": None})
        )

        layout = discover_trial_artifacts(trial_dir)

        assert layout.seats == ("coder-1", "idle", "lead")
        assert "idle" not in layout.seat_trajectories

    @pytest.mark.unit
    def test_discovery_is_bounded(self, tmp_path, monkeypatch):
        trial_dir = _agent_system_trial(tmp_path)
        monkeypatch.setattr("harbor.analyze.analyzer._MAX_DISCOVERY_DEPTH", 1)
        assert discover_trial_artifacts(trial_dir).service_streams == (
            "system/coordkit/commands.jsonl",
            "system/coordkit/messages.jsonl",
            "system/coordkit/posts.jsonl",
        )

        monkeypatch.setattr("harbor.analyze.analyzer._MAX_DISCOVERY_ENTRIES", 1)
        assert len(discover_trial_artifacts(trial_dir).service_streams) <= 1


class TestMultiAgentInstruction:
    @pytest.mark.unit
    def test_seats_trial_lists_every_seat(self, tmp_path):
        task_dir = tmp_path / "task"
        _write(task_dir / "instruction.md", "Do the thing.")
        _write(task_dir / "task.toml", "")
        _write(task_dir / "seats" / "alice" / "instruction.md", "Lead.")
        _write(task_dir / "instructions" / "bob.md", "Review.")

        wrapper = _assemble(tmp_path, _seats_trial(tmp_path), task_dir)
        instruction = (wrapper / "instruction.md").read_text()

        assert "This is a multi-agent trial." in instruction
        assert "- /app/trial/seats/alice/trajectory.json — seat 'alice'" in instruction
        assert (
            "- /app/trial/seats/bob/agent/trajectory.json — seat 'bob'" in instruction
        )
        assert "- seat 'carol' recorded no trajectory" in instruction
        assert (
            "- /app/task/seats/alice/instruction.md — what seat 'alice'" in instruction
        )
        assert "- /app/task/instructions/bob.md — what seat 'bob'" in instruction
        assert "/app/task/seats/carol" not in instruction
        assert "/app/trial/agent/trajectory.json does not exist" in instruction
        assert "{multi_agent_section}" not in instruction
        for criterion in load_rubric(MULTI_AGENT_RUBRIC_PATH).criteria:
            assert f"- {criterion.name}: " in instruction

    @pytest.mark.unit
    def test_agent_system_trial_lists_streams_and_grading(self, tmp_path):
        wrapper = _assemble(tmp_path, _agent_system_trial(tmp_path))
        instruction = (wrapper / "instruction.md").read_text()

        for rel in (
            "agent/lead/trajectory.json",
            "agent/coder-1/trajectory.json",
            "system/coordkit/commands.jsonl",
            "system/coordkit/messages.jsonl",
            "system/coordkit/posts.jsonl",
            "system/grading/step-1/coder-1/reward.json",
        ):
            assert f"- /app/trial/{rel} — " in instruction
            assert (wrapper / "environment" / "trial" / rel).is_file()
        assert "does not exist for this trial" not in instruction
        assert "/app/task/" not in instruction
        assert "system/snapshots" not in instruction
        assert "\n\nThis is a multi-agent trial." in instruction
        assert "grading output for one candidate\n\nEvaluate each" in instruction

    @pytest.mark.unit
    def test_template_without_placeholder_still_gets_section(self, tmp_path):
        wrapper = _assemble(
            tmp_path, _seats_trial(tmp_path), template="Analyze {trial_path}."
        )
        instruction = (wrapper / "instruction.md").read_text()

        assert instruction.startswith(
            "Analyze /app/trial.\n\nThis is a multi-agent trial."
        )
        assert "/app/trial/seats/alice/trajectory.json" in instruction

    @pytest.mark.unit
    def test_single_agent_prompt_is_unchanged(self, tmp_path):
        trial_dir = _trial(tmp_path)
        _write(trial_dir / "agent" / "trajectory.json")
        _write(trial_dir / "agent" / "sessions" / "log.jsonl", "")
        _write(trial_dir / "verifier" / "test-stdout.txt", "ok")
        _write(trial_dir / "exception.txt", "boom")

        layout = discover_trial_artifacts(trial_dir)
        wrapper = _assemble(tmp_path, trial_dir)
        instruction = (wrapper / "instruction.md").read_text()

        assert layout == TrialArtifactLayout(
            is_multi_agent=False,
            seats=(),
            seat_trajectories={},
            service_streams=(),
            grading_paths=(),
            has_root_trajectory=True,
            has_verifier_stdout=True,
            has_exception=True,
        )
        legacy_template = DEFAULT_TEMPLATE.replace("{multi_agent_section}\n", "\n")
        assert "{multi_agent_section}" not in legacy_template
        legacy = legacy_template.format(
            trial_path="/app/trial",
            task_section=(
                "The task definition is not available. Use the trajectory and "
                "test output to infer what the task required."
            ),
            criteria_guidance="\n".join(
                f"- {c.name}: {c.guidance}"
                for c in load_rubric(MULTI_AGENT_RUBRIC_PATH).criteria
            ),
        )
        assert instruction.startswith(legacy.rstrip() + "\n\n")
        assert "multi-agent trial" not in instruction.split("Guidance:")[0]


class TestMultiAgentRubric:
    @pytest.mark.unit
    def test_rubric_loads_and_builds_response_model(self):
        rubric = load_rubric(MULTI_AGENT_RUBRIC_PATH)
        names = [c.name for c in rubric.criteria]

        assert names == [
            "duplicate_or_conflicting_work",
            "ignored_peer_communication",
            "coordination_overhead_or_churn",
            "seat_failure_or_stall",
            "verifier_or_sandbox_integrity",
        ]
        assert all(c.description and c.guidance for c in rubric.criteria)

        response_model = build_analyze_response_model(rubric)
        check = {"outcome": "not_applicable", "explanation": "one seat"}
        parsed = response_model.model_validate(
            {"summary": "s", "checks": {name: check for name in names}}
        )
        assert set(parsed.model_dump()["checks"]) == set(names)
        with pytest.raises(ValueError):
            response_model.model_validate(
                {"summary": "s", "checks": {name: check for name in names[:-1]}}
            )


class TestSymlinkSafeStaging:
    SECRET = "host-secret-do-not-leak"

    def _assert_no_leak(self, tmp_path: Path) -> None:
        work = tmp_path / "work"
        assert not (work / "analyze-task").exists()
        leaked = [
            p
            for p in work.rglob("*")
            if p.is_file() and self.SECRET in p.read_text(errors="ignore")
        ]
        assert leaked == []

    @pytest.mark.unit
    @pytest.mark.parametrize("nested", [False, True])
    def test_trial_symlink_to_outside_file_is_refused(self, tmp_path, nested):
        secret = _write(tmp_path / "host" / "secret.txt", self.SECRET)
        trial_dir = _trial(tmp_path)
        link = trial_dir / ("agent/logs/deep/leak.txt" if nested else "leak.txt")
        link.parent.mkdir(parents=True, exist_ok=True)
        link.symlink_to(secret)

        with pytest.raises(ValueError, match="Refusing symlink escaping source root"):
            _assemble(tmp_path, trial_dir)

        self._assert_no_leak(tmp_path)

    @pytest.mark.unit
    def test_trial_symlink_to_outside_dir_is_refused(self, tmp_path):
        _write(tmp_path / "host" / "secret.txt", self.SECRET)
        trial_dir = _trial(tmp_path)
        (trial_dir / "artifacts").symlink_to(
            tmp_path / "host", target_is_directory=True
        )

        with pytest.raises(ValueError, match=r"source root: .*artifacts$"):
            _assemble(tmp_path, trial_dir)

        self._assert_no_leak(tmp_path)

    @pytest.mark.unit
    def test_task_symlink_escape_is_refused_before_any_copy(self, tmp_path):
        secret = _write(tmp_path / "host" / "secret.txt", self.SECRET)
        task_dir = tmp_path / "task"
        _write(task_dir / "instruction.md", "Do the thing.")
        (task_dir / "tests").mkdir()
        (task_dir / "tests" / "fixture.txt").symlink_to(secret)

        with pytest.raises(ValueError, match="Refusing symlink escaping source root"):
            _assemble(tmp_path, _trial(tmp_path), task_dir)

        self._assert_no_leak(tmp_path)

    @pytest.mark.unit
    def test_failed_staging_removes_a_stale_wrapper(self, tmp_path):
        trial_dir = _trial(tmp_path)
        _assemble(tmp_path, trial_dir)
        (trial_dir / "leak.txt").symlink_to(
            _write(tmp_path / "host" / "secret.txt", self.SECRET)
        )

        with pytest.raises(ValueError, match="Refusing symlink escaping source root"):
            _assemble(tmp_path, trial_dir)

        self._assert_no_leak(tmp_path)

    @pytest.mark.unit
    def test_dangling_and_looping_symlinks_are_refused(self, tmp_path):
        trial_dir = _trial(tmp_path)
        (trial_dir / "dangling").symlink_to(trial_dir / "missing")
        with pytest.raises(ValueError, match="Refusing symlink escaping source root"):
            _assemble(tmp_path, trial_dir)

        (trial_dir / "dangling").unlink()
        (trial_dir / "loop").symlink_to(trial_dir / "loop")
        with pytest.raises(ValueError, match="Refusing symlink escaping source root"):
            _assemble(tmp_path, trial_dir)

    @pytest.mark.unit
    def test_directory_cycle_inside_root_is_refused(self, tmp_path):
        trial_dir = _trial(tmp_path)
        (trial_dir / "agent").mkdir()
        (trial_dir / "agent" / "self").symlink_to(trial_dir, target_is_directory=True)

        with pytest.raises(ValueError, match="Refusing to stage oversized tree"):
            _assemble(tmp_path, trial_dir)

        self._assert_no_leak(tmp_path)

    @pytest.mark.unit
    def test_symlink_inside_root_is_copied_as_a_file(self, tmp_path):
        trial_dir = _trial(tmp_path)
        _write(trial_dir / "agent" / "trajectory.json", '{"steps": []}')
        (trial_dir / "latest.json").symlink_to(trial_dir / "agent" / "trajectory.json")

        wrapper = _assemble(tmp_path, trial_dir)

        staged = wrapper / "environment" / "trial" / "latest.json"
        assert not staged.is_symlink()
        assert staged.read_text() == '{"steps": []}'

    @pytest.mark.unit
    def test_skipped_names_are_not_inspected(self, tmp_path):
        secret = _write(tmp_path / "host" / "secret.txt", self.SECRET)
        trial_dir = _trial(tmp_path)
        (trial_dir / "analysis.json").symlink_to(secret)
        (trial_dir / ".git").symlink_to(tmp_path / "host", target_is_directory=True)

        wrapper = _assemble(tmp_path, trial_dir)

        staged = wrapper / "environment" / "trial"
        assert not (staged / "analysis.json").exists()
        assert not (staged / ".git").exists()
        assert (staged / "result.json").is_file()


def _job_with_rewards(tmp_path: Path, rewards_by_trial: dict[str, object]) -> Path:
    job_dir = tmp_path / "job"
    _write(job_dir / "job.log", "")
    for name, rewards in rewards_by_trial.items():
        trial_dir = _trial(job_dir, name=name)
        result = TrialResult(
            task_name="t",
            trial_name=name,
            trial_uri=f"file://{trial_dir}",
            task_id=LocalTaskId(path=tmp_path / "task"),
            task_checksum="abc123",
            config=TrialConfig(task=TaskConfig(path=tmp_path / "task")),
            agent_info=AgentInfo(name="oracle", version="1"),
            agent_result=AgentContext(),
        )
        data = json.loads(result.model_dump_json())
        data["verifier_result"] = {"rewards": rewards}
        (trial_dir / "result.json").write_text(json.dumps(data))
    return job_dir


class TestHonestRewardFilter:
    REWARDS: dict[str, object] = {
        "bool-true": {"reward": True},
        "bool-single-key": {"score": True},
        "float-one": {"reward": 1.0},
        "int-one": {"reward": 1},
        "single-key-score": {"score": 1.0},
        "multi-key-reward-one": {"reward": 1.0, "style": 0.2},
        "multi-key-no-reward": {"score": 1.0, "style": 1.0},
        "partial": {"reward": 0.5},
        "zero": {"reward": 0},
        "no-rewards": None,
    }
    PASSING = ["float-one", "int-one", "multi-key-reward-one", "single-key-score"]

    @pytest.mark.unit
    def test_passing_filter_rejects_bools_and_accepts_single_key(self, tmp_path):
        job_dir = _job_with_rewards(tmp_path, self.REWARDS)

        passing = _get_trial_dirs(job_dir, filter_passing=True)

        assert [d.name for d in passing] == self.PASSING

    @pytest.mark.unit
    def test_failing_filter_is_the_complement(self, tmp_path):
        job_dir = _job_with_rewards(tmp_path, self.REWARDS)

        failing = _get_trial_dirs(job_dir, filter_passing=False)

        assert [d.name for d in failing] == sorted(
            set(self.REWARDS) - set(self.PASSING)
        )
        assert len(_get_trial_dirs(job_dir)) == len(self.REWARDS)
