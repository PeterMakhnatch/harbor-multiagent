import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from harbor.models.agent.context import AgentContext, ModelUsage
from harbor.models.trajectories import Agent, Metrics, Step, Trajectory
from harbor.utils import trajectory_utils
from harbor.utils.trajectory_utils import (
    compute_model_usage,
    load_model_usage_from_trajectory,
)


def _step(step_id: int, model: str | None, **metrics: int | float) -> Step:
    return Step(
        step_id=step_id,
        source="agent",
        message="m",
        model_name=model,
        metrics=Metrics(**metrics) if metrics else None,
    )


def _trajectory(
    steps: list[Step],
    root_model: str | None = "main",
    subagents: list[Trajectory] | None = None,
    trajectory_id: str | None = None,
) -> Trajectory:
    return Trajectory(
        schema_version="ATIF-v1.7",
        session_id="s",
        trajectory_id=trajectory_id,
        agent=Agent(name="a", version="1", model_name=root_model),
        steps=steps,
        subagent_trajectories=subagents,
    )


@pytest.mark.unit
class TestComputeModelUsage:
    def test_sums_by_step_model(self):
        trajectory = _trajectory(
            [
                _step(1, "main", prompt_tokens=100, cached_tokens=40, cost_usd=0.01),
                _step(2, "small", prompt_tokens=10, completion_tokens=5),
                _step(3, "main", completion_tokens=20, cost_usd=0.02),
            ]
        )

        assert compute_model_usage(trajectory) == {
            "main": ModelUsage(
                n_input_tokens=100, n_cache_tokens=40, n_output_tokens=20, cost_usd=0.03
            ),
            "small": ModelUsage(n_input_tokens=10, n_output_tokens=5),
        }

    def test_step_without_model_uses_root_model(self):
        trajectory = _trajectory([_step(1, None, prompt_tokens=7)])

        assert compute_model_usage(trajectory) == {"main": ModelUsage(n_input_tokens=7)}

    def test_skips_steps_without_metrics_or_model(self):
        trajectory = _trajectory(
            [_step(1, "main"), _step(2, None, prompt_tokens=7)], root_model=None
        )

        assert compute_model_usage(trajectory) == {}

    def test_unpriced_step_makes_model_cost_unknown(self):
        trajectory = _trajectory(
            [
                _step(1, "main", prompt_tokens=100, cost_usd=0.01),
                _step(2, "main", prompt_tokens=100),
                _step(3, "small", prompt_tokens=10, cost_usd=0.001),
            ]
        )

        usage = compute_model_usage(trajectory)

        assert usage["main"] == ModelUsage(n_input_tokens=200, cost_usd=None)
        assert usage["small"] == ModelUsage(n_input_tokens=10, cost_usd=0.001)

    def test_includes_embedded_subagents(self):
        sub = _trajectory(
            [_step(1, None, prompt_tokens=3)], root_model="small", trajectory_id="sub"
        )
        trajectory = _trajectory([_step(1, "main", prompt_tokens=5)], subagents=[sub])

        assert compute_model_usage(trajectory) == {
            "main": ModelUsage(n_input_tokens=5),
            "small": ModelUsage(n_input_tokens=3),
        }

    def test_deep_graph(self):
        trajectory = _trajectory([_step(1, None, prompt_tokens=2)], root_model="leaf")
        for _ in range(1100):
            parent = _trajectory([_step(1, None, prompt_tokens=1)])
            parent.subagent_trajectories = [trajectory]
            trajectory = parent

        assert compute_model_usage(trajectory) == {
            "main": ModelUsage(n_input_tokens=1100),
            "leaf": ModelUsage(n_input_tokens=2),
        }

    def test_cyclic_graph_counts_shared_nodes_once(self):
        root, left, right, shared = [
            _trajectory([_step(1, None, prompt_tokens=count)]) for count in (1, 2, 4, 8)
        ]
        root.subagent_trajectories = [left, right]
        left.subagent_trajectories = [shared]
        right.subagent_trajectories = [shared]
        shared.subagent_trajectories = [root]

        assert compute_model_usage(root) == {"main": ModelUsage(n_input_tokens=15)}

    def test_graph_cap_rejects_partial_totals(self, monkeypatch, tmp_path: Path):
        sub = _trajectory([_step(1, None, prompt_tokens=2)], trajectory_id="sub")
        trajectory = _trajectory([_step(1, None, prompt_tokens=1)], subagents=[sub])
        path = tmp_path / "trajectory.json"
        path.write_text(json.dumps(trajectory.to_json_dict()))
        monkeypatch.setattr(trajectory_utils, "_MAX_TRAJECTORY_NODES", 1)

        with pytest.raises(ValueError):
            compute_model_usage(trajectory)
        assert load_model_usage_from_trajectory(path) is None

    @pytest.mark.parametrize(
        "invalid", [True, -1, float("nan"), float("inf"), -float("inf")]
    )
    def test_invalid_tokens_are_zero(self, invalid):
        invalid_step = _step(2, "main")
        invalid_step.metrics = Metrics.model_construct(
            prompt_tokens=invalid,
            cached_tokens=invalid,
            completion_tokens=invalid,
            cost_usd=invalid,
        )
        mixed_step = _step(3, "main")
        mixed_step.metrics = Metrics.model_construct(
            prompt_tokens=invalid, completion_tokens=3, cost_usd=0.02
        )
        trajectory = _trajectory(
            [
                _step(
                    1,
                    "main",
                    prompt_tokens=10,
                    cached_tokens=3,
                    completion_tokens=2,
                    cost_usd=0.01,
                ),
                invalid_step,
                mixed_step,
            ]
        )

        assert compute_model_usage(trajectory) == {
            "main": ModelUsage(
                n_input_tokens=10, n_cache_tokens=3, n_output_tokens=5, cost_usd=0.03
            ),
        }

    @pytest.mark.parametrize(
        "invalid", [None, True, -1, float("nan"), float("inf"), -float("inf")]
    )
    @pytest.mark.parametrize(
        ("field", "expected"),
        [
            ("prompt_tokens", ModelUsage(n_input_tokens=5, n_cache_tokens=2)),
            (
                "completion_tokens",
                ModelUsage(n_input_tokens=2, n_output_tokens=3, n_cache_tokens=2),
            ),
            ("cached_tokens", ModelUsage(n_input_tokens=2, n_cache_tokens=5)),
        ],
    )
    def test_invalid_cost_is_unknown_for_token_bearing_step(
        self, invalid, field, expected
    ):
        invalid_step = _step(2, "main")
        invalid_step.metrics = Metrics.model_construct(
            **{field: 3, "cost_usd": invalid}
        )
        trajectory = _trajectory(
            [
                _step(1, "main", prompt_tokens=2, cached_tokens=2, cost_usd=0.01),
                invalid_step,
            ]
        )

        assert compute_model_usage(trajectory) == {"main": expected}


@pytest.mark.unit
class TestLoadModelUsageFromTrajectory:
    @pytest.fixture
    def trajectory_file(self, tmp_path: Path) -> Path:
        path = tmp_path / "trajectory.json"
        path.write_text(
            json.dumps(_trajectory([_step(1, "main", prompt_tokens=5)]).to_json_dict())
        )
        return path

    def test_reads_file(self, trajectory_file: Path):
        assert load_model_usage_from_trajectory(trajectory_file) == {
            "main": ModelUsage(n_input_tokens=5)
        }

    def test_missing_or_invalid_file_returns_none(self, tmp_path: Path):
        invalid = tmp_path / "trajectory.json"
        invalid.write_text("{not json")

        assert load_model_usage_from_trajectory(tmp_path / "missing.json") is None
        assert load_model_usage_from_trajectory(invalid) is None

    def test_no_usage_returns_none(self, tmp_path: Path):
        path = tmp_path / "trajectory.json"
        path.write_text(json.dumps(_trajectory([_step(1, "main")]).to_json_dict()))

        assert load_model_usage_from_trajectory(path) is None

    def test_rejects_symlink(self, trajectory_file: Path):
        link = trajectory_file.with_name("link.json")
        link.symlink_to(trajectory_file)

        assert load_model_usage_from_trajectory(link) is None

    @pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="FIFOs require POSIX")
    def test_rejects_fifo_without_blocking(self, tmp_path: Path):
        path = tmp_path / "trajectory.json"
        os.mkfifo(path)

        subprocess.run(
            [
                sys.executable,
                "-c",
                "import sys; from pathlib import Path; "
                "from harbor.utils.trajectory_utils import "
                "load_model_usage_from_trajectory; "
                "assert load_model_usage_from_trajectory(Path(sys.argv[1])) is None",
                str(path),
            ],
            check=True,
            timeout=5,
        )

    def test_rejects_oversized_valid_json(self, trajectory_file: Path, monkeypatch):
        size = trajectory_file.stat().st_size
        monkeypatch.setattr(trajectory_utils, "_MAX_TRAJECTORY_BYTES", size)
        assert load_model_usage_from_trajectory(trajectory_file) == {
            "main": ModelUsage(n_input_tokens=5)
        }

        monkeypatch.setattr(trajectory_utils, "_MAX_TRAJECTORY_BYTES", size - 1)
        assert load_model_usage_from_trajectory(trajectory_file) is None

    def test_enforces_root_containment(self, trajectory_file: Path, tmp_path: Path):
        root = tmp_path / "root"
        inside = root / "logs" / "trajectory.json"
        inside.parent.mkdir(parents=True)
        inside.write_bytes(trajectory_file.read_bytes())
        escaped = root / "outside"
        escaped.symlink_to(tmp_path, target_is_directory=True)

        assert load_model_usage_from_trajectory(inside, root=root) == {
            "main": ModelUsage(n_input_tokens=5)
        }
        assert load_model_usage_from_trajectory(trajectory_file, root=root) is None
        assert (
            load_model_usage_from_trajectory(root / ".." / inside.name, root=root)
            is None
        )
        assert (
            load_model_usage_from_trajectory(escaped / "trajectory.json", root=root)
            is None
        )

    def test_replaces_invalid_utf8(self, trajectory_file: Path):
        trajectory_file.write_bytes(
            trajectory_file.read_bytes().replace(b'"main"', b'"bad-\xff"')
        )

        assert load_model_usage_from_trajectory(trajectory_file) == {
            "bad-\ufffd": ModelUsage(n_input_tokens=5)
        }

    @pytest.mark.parametrize(
        "field", ["prompt_tokens", "cached_tokens", "completion_tokens", "cost_usd"]
    )
    def test_rejects_json_boolean_as_number(self, trajectory_file: Path, field):
        payload = json.loads(trajectory_file.read_text())
        payload["steps"][0]["metrics"][field] = True
        trajectory_file.write_text(json.dumps(payload))

        assert load_model_usage_from_trajectory(trajectory_file) is None


@pytest.mark.unit
def test_agent_context_model_usage_defaults_to_none_and_counts_as_empty():
    assert AgentContext().is_empty()
    assert not AgentContext(model_usage={"m": ModelUsage()}).is_empty()
