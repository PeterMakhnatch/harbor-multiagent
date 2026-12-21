import logging
import math
import os
import re
from collections.abc import Mapping
from typing import Literal

from pydantic import BaseModel, ConfigDict, field_validator

from harbor.models.trial.config import ServiceVolumeConfig


_CONTROL_CHARS = re.compile(r"[\x00-\x1f\x7f-\x9f]")


class ComposeInfraEnvVars(BaseModel):
    """Docker Compose template infrastructure environment variables."""

    model_config = ConfigDict(validate_assignment=True)

    main_image_name: str
    context_dir: str
    prebuilt_image_name: str | None = None
    egress_control_sidecar_image_name: str | None = None
    egress_control_initial_network_mode: str | None = None
    egress_control_initial_allowed_hosts: str | None = None
    cpus: int | float | None = None
    memory: str | None = None

    @field_validator(
        "main_image_name",
        "context_dir",
        "prebuilt_image_name",
        "egress_control_sidecar_image_name",
        "egress_control_initial_network_mode",
        "egress_control_initial_allowed_hosts",
    )
    @classmethod
    def _validate_string(cls, value: str | None) -> str | None:
        if value is not None and _CONTROL_CHARS.search(value):
            raise ValueError(
                "Compose infrastructure values must not contain control characters"
            )
        return value

    @field_validator("cpus")
    @classmethod
    def _validate_cpus(cls, value: int | float | None) -> int | float | None:
        if value is not None and (
            value <= 0 or (isinstance(value, float) and not math.isfinite(value))
        ):
            raise ValueError("cpus must be finite and positive")
        return value

    @field_validator("memory")
    @classmethod
    def _validate_memory(cls, value: str | None) -> str | None:
        if value is not None and (
            _CONTROL_CHARS.search(value) or any(char.isspace() for char in value)
        ):
            raise ValueError("memory must not contain whitespace or control characters")
        return value

    def to_env_dict(self, include_os_env: bool = False) -> dict[str, str]:
        env_dict = os.environ.copy() if include_os_env else {}
        for field_name, value in self.model_dump(exclude_none=True).items():
            env_dict[field_name.upper()] = str(value)
        return env_dict


def merge_compose_env(
    *,
    base_env: Mapping[str, str] | None = None,
    user_env: Mapping[str, str] | None = None,
    infra_env: Mapping[str, str],
    logger: logging.Logger,
    collision_label: str = "Task/persistent env vars",
) -> dict[str, str]:
    """Merge compose env vars with Harbor infra vars taking precedence."""
    env_vars: dict[str, str] = {}
    for layer in (base_env, user_env, infra_env):
        if layer is None:
            continue
        for key, value in layer.items():
            if _CONTROL_CHARS.search(key):
                raise ValueError(
                    "Compose environment keys must not contain control characters"
                )
            if "\x00" in value:
                raise ValueError("Compose environment values must not contain NUL")
            env_vars[key] = value

    if user_env and (collisions := sorted(user_env.keys() & infra_env.keys())):
        logger.warning(
            "%s are reserved by Harbor compose infra and will be ignored: %s",
            collision_label,
            ", ".join(collisions),
        )

    return env_vars


_LEGACY_LOG_MOUNT_SUFFIXES = {
    "verifier": "VERIFIER_LOGS",
    "agent": "AGENT_LOGS",
    "artifacts": "ARTIFACTS",
}


def legacy_log_mount_env_vars(
    mounts: list[ServiceVolumeConfig],
    *,
    host_value: Literal["source", "target"],
) -> dict[str, str]:
    """Compose env vars kept for old task-authored log mounts."""
    env_vars: dict[str, str] = {}
    for mount in mounts:
        target = mount.get("target")
        host = mount.get(host_value)
        if (
            mount.get("type") != "bind"
            or not isinstance(target, str)
            or not target
            or not isinstance(host, str)
            or not host
        ):
            continue
        if _CONTROL_CHARS.search(target) or _CONTROL_CHARS.search(host):
            raise ValueError(
                "Compose log mount paths must not contain control characters"
            )

        suffix = target.replace("\\", "/").rstrip("/").rsplit("/", 1)[-1]
        legacy_name = _LEGACY_LOG_MOUNT_SUFFIXES.get(suffix)
        if legacy_name is None:
            continue

        env_vars[f"ENV_{legacy_name}_PATH"] = target
        env_vars[f"HOST_{legacy_name}_PATH"] = host
    return env_vars
