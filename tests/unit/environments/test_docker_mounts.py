"""DockerEnvironment volume generation is driven by the explicit `mounts` list."""

import json
import logging
from pathlib import Path
from typing import cast
from unittest.mock import AsyncMock, patch

import pytest

from harbor.environments.docker import self_bind_mount
from harbor.environments.docker.compose_env import (
    ComposeInfraEnvVars,
    legacy_log_mount_env_vars,
    merge_compose_env,
)
from harbor.environments.docker.docker import DockerEnvironment
from harbor.models.task.config import EnvironmentConfig
from harbor.models.trial.config import ServiceVolumeConfig
from harbor.models.trial.paths import EnvironmentPaths, TrialPaths


@pytest.fixture
def temp_trial(tmp_path: Path):
    env_dir = tmp_path / "environment"
    env_dir.mkdir()
    (env_dir / "Dockerfile").write_text("FROM ubuntu:22.04\n")
    trial_dir = tmp_path / "trial"
    trial_dir.mkdir()
    trial_paths = TrialPaths(trial_dir=trial_dir)
    trial_paths.mkdir()
    return env_dir, trial_paths


def _make_env(env_dir, trial_paths, *, mounts=None, extra_docker_compose=None):
    with patch.object(
        DockerEnvironment, "_detect_windows_containers", return_value=False
    ):
        env = DockerEnvironment(
            environment_dir=env_dir,
            environment_name="test",
            session_id="test__abc",
            trial_paths=trial_paths,
            task_env_config=EnvironmentConfig(docker_image="ubuntu:22.04"),
            mounts=mounts,
            extra_docker_compose=extra_docker_compose,
        )
    env._validate_daemon_mode = lambda: None
    env._validate_image_os = AsyncMock(return_value=None)
    return env


class TestComposeEnvVars:
    def test_compose_env_vars_model_has_no_path_fields(self):
        fields = set(ComposeInfraEnvVars.model_fields)
        for forbidden in (
            "host_verifier_logs_path",
            "host_agent_logs_path",
            "host_artifacts_path",
            "env_verifier_logs_path",
            "env_agent_logs_path",
            "env_artifacts_path",
        ):
            assert forbidden not in fields, (
                f"ComposeInfraEnvVars should not declare {forbidden!r}"
            )

    @pytest.mark.parametrize(
        "field",
        [
            "main_image_name",
            "context_dir",
            "prebuilt_image_name",
            "egress_control_sidecar_image_name",
            "egress_control_initial_network_mode",
            "egress_control_initial_allowed_hosts",
        ],
    )
    @pytest.mark.parametrize(
        "control", ["\x00", "\n", "\r", "\t", "\x1f", "\x7f", "\x9f"]
    )
    def test_infra_rejects_control_characters(self, field, control):
        fields = {"main_image_name": "test", "context_dir": "/some path"}
        fields[field] = f"bad{control}value"
        with pytest.raises(ValueError, match="control characters"):
            ComposeInfraEnvVars(**fields)

    def test_infra_rejects_invalid_assignment(self):
        infra = ComposeInfraEnvVars(main_image_name="test", context_dir="/some path")
        with pytest.raises(ValueError, match="control characters"):
            infra.egress_control_sidecar_image_name = "bad\nimage"
        assert infra.egress_control_sidecar_image_name is None

    @pytest.mark.parametrize(
        "cpus", [0, -1, -0.5, float("nan"), float("inf"), float("-inf")]
    )
    def test_infra_rejects_invalid_cpus(self, cpus):
        with pytest.raises(ValueError, match="finite and positive"):
            ComposeInfraEnvVars(
                main_image_name="test", context_dir="/some path", cpus=cpus
            )

    @pytest.mark.parametrize(
        "char", [" ", "\u00a0", "\t", "\n", "\x00", "\x7f", "\x9f"]
    )
    def test_infra_rejects_memory_whitespace_and_controls(self, char):
        with pytest.raises(ValueError, match="whitespace or control characters"):
            ComposeInfraEnvVars(
                main_image_name="test", context_dir="/some path", memory=f"512{char}M"
            )

    @pytest.mark.parametrize("cpus", [None, 2, 0.5])
    def test_infra_preserves_valid_values(self, cpus):
        result = ComposeInfraEnvVars(
            main_image_name="test",
            context_dir="/some path",
            egress_control_initial_allowed_hosts="one.example two.example",
            memory="512M",
            cpus=cpus,
        ).to_env_dict()
        expected = {
            "MAIN_IMAGE_NAME": "test",
            "CONTEXT_DIR": "/some path",
            "EGRESS_CONTROL_INITIAL_ALLOWED_HOSTS": "one.example two.example",
            "MEMORY": "512M",
        }
        if cpus is not None:
            expected["CPUS"] = str(cpus)
        assert result == expected

    @pytest.mark.parametrize("layer", ["base_env", "user_env", "infra_env"])
    @pytest.mark.parametrize(
        "control", ["\x00", "\n", "\r", "\t", "\x1f", "\x7f", "\x9f"]
    )
    def test_merge_rejects_invalid_keys_before_collisions(self, layer, control, caplog):
        layers = {
            "base_env": {"RESERVED": "base"},
            "user_env": {"RESERVED": "user"},
            "infra_env": {"RESERVED": "infra"},
        }
        layers[layer][f"BAD{control}KEY"] = "value"
        with pytest.raises(
            ValueError, match="keys must not contain control characters"
        ):
            merge_compose_env(**layers, logger=logging.getLogger(__name__))
        assert not caplog.records

    @pytest.mark.parametrize("layer", ["base_env", "user_env", "infra_env"])
    def test_merge_rejects_nul_values_before_collisions(self, layer, caplog):
        layers = {
            "base_env": {"RESERVED": "base"},
            "user_env": {"RESERVED": "user"},
            "infra_env": {"RESERVED": "infra"},
        }
        layers[layer]["RESERVED"] = "private-value\x00"
        with pytest.raises(ValueError, match="values must not contain NUL") as exc:
            merge_compose_env(**layers, logger=logging.getLogger(__name__))
        assert "private-value" not in str(exc.value)
        assert not caplog.records

    def test_merge_preserves_multiline_values_and_infra_precedence(self):
        result = merge_compose_env(
            base_env={"BASE": "line 1\nline 2", "USER": "old", "INFRA": "old"},
            user_env={"USER": "line 1\r\nline 2", "INFRA": "user"},
            infra_env={"INFRA": "line 1\nline 2"},
            logger=logging.getLogger(__name__),
        )
        assert result == {
            "BASE": "line 1\nline 2",
            "USER": "line 1\r\nline 2",
            "INFRA": "line 1\nline 2",
        }

    @pytest.mark.parametrize(
        "mount",
        [
            {"type": "bind", "target": "/logs/agent"},
            {"type": "bind", "target": "/logs/agent", "source": None},
            {"type": "bind", "target": "/logs/agent", "source": 123},
            {"type": "bind", "target": "/logs/agent", "source": ""},
            {"type": "bind", "target": 123, "source": "/host"},
        ],
    )
    def test_legacy_mounts_ignore_invalid_path_types(self, mount):
        assert (
            legacy_log_mount_env_vars(
                [cast(ServiceVolumeConfig, mount)], host_value="source"
            )
            == {}
        )

    def test_legacy_mounts_accept_paths_with_spaces_and_target_as_host(self):
        target = "/log dir/agent"
        mount: ServiceVolumeConfig = {
            "type": "bind",
            "target": target,
            "source": "/host dir/agent",
        }
        assert legacy_log_mount_env_vars([mount], host_value="source") == {
            "ENV_AGENT_LOGS_PATH": target,
            "HOST_AGENT_LOGS_PATH": "/host dir/agent",
        }
        mount_without_source = cast(
            ServiceVolumeConfig, {"type": "bind", "target": target}
        )
        assert legacy_log_mount_env_vars(
            [mount_without_source], host_value="target"
        ) == {
            "ENV_AGENT_LOGS_PATH": target,
            "HOST_AGENT_LOGS_PATH": target,
        }

    @pytest.mark.parametrize("field", ["source", "target"])
    @pytest.mark.parametrize("control", ["\x00", "\n", "\x7f", "\x9f"])
    def test_legacy_mounts_reject_control_characters(self, field, control):
        mount = {
            "type": "bind",
            "source": "/host/agent",
            "target": "/logs/agent",
        }
        mount[field] = f"/bad{control}path/agent"
        with pytest.raises(ValueError, match="log mount paths"):
            legacy_log_mount_env_vars(
                [cast(ServiceVolumeConfig, mount)], host_value="source"
            )

    def test_compose_env_dict_includes_legacy_path_vars_from_mounts(self, temp_trial):
        env_dir, trial_paths = temp_trial
        env = _make_env(
            env_dir,
            trial_paths,
            mounts=[
                {
                    "type": "bind",
                    "source": trial_paths.verifier_dir.resolve().absolute().as_posix(),
                    "target": str(EnvironmentPaths.verifier_dir),
                },
                {
                    "type": "bind",
                    "source": trial_paths.agent_dir.resolve().absolute().as_posix(),
                    "target": str(EnvironmentPaths.agent_dir),
                },
                {
                    "type": "bind",
                    "source": trial_paths.artifacts_dir.resolve().absolute().as_posix(),
                    "target": str(EnvironmentPaths.artifacts_dir),
                },
            ],
        )
        compose_env = env._compose_env_vars(include_os_env=False)
        assert (
            compose_env["HOST_VERIFIER_LOGS_PATH"]
            == trial_paths.verifier_dir.resolve().absolute().as_posix()
        )
        assert compose_env["ENV_VERIFIER_LOGS_PATH"] == str(
            EnvironmentPaths.verifier_dir
        )
        assert (
            compose_env["HOST_AGENT_LOGS_PATH"]
            == trial_paths.agent_dir.resolve().absolute().as_posix()
        )
        assert compose_env["ENV_AGENT_LOGS_PATH"] == str(EnvironmentPaths.agent_dir)
        assert (
            compose_env["HOST_ARTIFACTS_PATH"]
            == trial_paths.artifacts_dir.resolve().absolute().as_posix()
        )
        assert compose_env["ENV_ARTIFACTS_PATH"] == str(EnvironmentPaths.artifacts_dir)


class TestMountsFileGeneration:
    def test_self_bind_mount_preserves_selinux_label(self):
        mount: ServiceVolumeConfig = {
            "type": "bind",
            "source": "/host/agent",
            "target": str(EnvironmentPaths.agent_dir),
            "bind": {"selinux": "z"},
        }

        assert self_bind_mount(mount) == {
            "type": "bind",
            "source": str(EnvironmentPaths.agent_dir),
            "target": str(EnvironmentPaths.agent_dir),
            "bind": {"selinux": "z"},
        }

    def test_extra_compose_enables_compose_and_orders_before_mounts(self, temp_trial):
        env_dir, trial_paths = temp_trial
        extra = env_dir.parent / "extra.yaml"
        extra.write_text("services:\n  sidecar:\n    image: redis:7\n")
        env = _make_env(env_dir, trial_paths, extra_docker_compose=[extra])
        env._mounts_compose_path = env._write_mounts_compose_file()

        paths = env._docker_compose_paths
        assert env._uses_compose is True
        assert env._environment_docker_compose_path not in paths
        assert extra.resolve() in paths
        assert env._mounts_compose_path is not None
        assert paths.index(extra.resolve()) < paths.index(env._mounts_compose_path)
        env._cleanup_mounts_compose_file()

    def test_mounts_none_produces_no_base_volumes(self, temp_trial):
        """Without an explicit `mounts` list, the env declares no base binds.
        The trial is the sole source of mount policy."""
        env_dir, trial_paths = temp_trial
        env = _make_env(env_dir, trial_paths, mounts=None)
        env._mounts_compose_path = env._write_mounts_compose_file()

        assert env._mounts_compose_path.parent != trial_paths.trial_dir
        assert env._mounts_compose_path.name == "docker-compose-mounts.json"
        compose = json.loads(env._mounts_compose_path.read_text())
        assert compose["services"]["main"]["volumes"] == []
        env._cleanup_mounts_compose_file()

    def test_explicit_mounts_used_verbatim(self, temp_trial):
        env_dir, trial_paths = temp_trial
        explicit: list[ServiceVolumeConfig] = [
            {
                "type": "bind",
                "source": str(trial_paths.verifier_dir.resolve().absolute()),
                "target": "/logs/verifier",
            },
            {
                "type": "bind",
                "source": str(trial_paths.artifacts_dir.resolve().absolute()),
                "target": "/logs/artifacts",
            },
        ]
        env = _make_env(env_dir, trial_paths, mounts=explicit)
        env._mounts_compose_path = env._write_mounts_compose_file()

        assert env._mounts_compose_path.parent != trial_paths.trial_dir
        assert env._mounts_compose_path.name == "docker-compose-mounts.json"
        compose = json.loads(env._mounts_compose_path.read_text())
        volumes = compose["services"]["main"]["volumes"]
        targets = [v["target"] for v in volumes]
        assert targets == ["/logs/verifier", "/logs/artifacts"]
        assert "/logs/agent" not in targets
        env._cleanup_mounts_compose_file()

    def test_user_mount_does_not_enable_automatic_log_mounts(self, temp_trial):
        env_dir, trial_paths = temp_trial
        verifier_mounts: list[ServiceVolumeConfig] = [
            {
                "type": "bind",
                "source": str(trial_paths.verifier_dir.resolve().absolute()),
                "target": "/logs/verifier",
            },
        ]
        env = _make_env(env_dir, trial_paths, mounts=verifier_mounts)
        assert env.capabilities.mounted is True
        assert env.auto_mounting is False

    def test_mounts_is_single_source_of_truth(self, temp_trial):
        """Explicit mounts are passed through unchanged."""
        env_dir, trial_paths = temp_trial
        combined: list[ServiceVolumeConfig] = [
            {
                "type": "bind",
                "source": str(trial_paths.verifier_dir.resolve().absolute()),
                "target": "/logs/verifier",
            },
            {
                "type": "bind",
                "source": "/host/extra",
                "target": "/container/extra",
            },
        ]
        env = _make_env(env_dir, trial_paths, mounts=combined)
        env._mounts_compose_path = env._write_mounts_compose_file()

        assert env._mounts_compose_path.parent != trial_paths.trial_dir
        assert env._mounts_compose_path.name == "docker-compose-mounts.json"
        compose = json.loads(env._mounts_compose_path.read_text())
        targets = [v["target"] for v in compose["services"]["main"]["volumes"]]
        assert targets == ["/logs/verifier", "/container/extra"]
        env._cleanup_mounts_compose_file()

    def test_mounts_compose_file_cleanup_removes_temp_file(self, temp_trial):
        env_dir, trial_paths = temp_trial
        env = _make_env(env_dir, trial_paths, mounts=None)
        env._mounts_compose_path = env._write_mounts_compose_file()
        path = env._mounts_compose_path
        temp_dir = path.parent

        assert path is not None
        assert path.exists()
        assert path.parent != trial_paths.trial_dir

        env._cleanup_mounts_compose_file()

        assert env._mounts_compose_temp_dir is None
        assert env._mounts_compose_path is None
        assert not path.exists()
        assert not temp_dir.exists()

    @pytest.mark.asyncio
    async def test_stop_removes_mounts_compose_temp_file(self, temp_trial):
        env_dir, trial_paths = temp_trial
        env = _make_env(env_dir, trial_paths, mounts=None)
        env._mounts_compose_path = env._write_mounts_compose_file()
        path = env._mounts_compose_path
        temp_dir = path.parent
        env.prepare_logs_for_host = AsyncMock()
        env._run_docker_compose_command = AsyncMock()

        assert path is not None
        assert path.exists()

        await env.stop(delete=False)

        env._run_docker_compose_command.assert_awaited_once_with(["down"])
        assert env._mounts_compose_temp_dir is None
        assert env._mounts_compose_path is None
        assert not path.exists()
        assert not temp_dir.exists()
