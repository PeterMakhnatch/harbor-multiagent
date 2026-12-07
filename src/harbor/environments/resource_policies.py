import math

from harbor.environments.capabilities import EnvironmentResourceCapabilities
from harbor.models.trial.config import ResourceMode


def validate_resource_capabilities(
    *,
    environment_label: str,
    resource_capabilities: EnvironmentResourceCapabilities,
    cpu_enforcement_policy: ResourceMode,
    memory_enforcement_policy: ResourceMode,
) -> None:
    checks = (
        (
            "CPU",
            cpu_enforcement_policy,
            resource_capabilities.cpu_limit,
            resource_capabilities.cpu_request,
        ),
        (
            "memory",
            memory_enforcement_policy,
            resource_capabilities.memory_limit,
            resource_capabilities.memory_request,
        ),
    )
    for label, mode, supports_limit, supports_request in checks:
        if mode in (ResourceMode.AUTO, ResourceMode.IGNORE):
            continue
        if mode in (ResourceMode.LIMIT, ResourceMode.GUARANTEE) and not supports_limit:
            raise ValueError(
                f"{environment_label} environment does not support "
                f"{label} resource limits."
            )
        if (
            mode in (ResourceMode.REQUEST, ResourceMode.GUARANTEE)
            and not supports_request
        ):
            raise ValueError(
                f"{environment_label} environment does not support "
                f"{label} resource requests."
            )


def _validate_resource_value(label: str, value: object) -> None:
    if value is None:
        return
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or value < 0
        or (isinstance(value, float) and not math.isfinite(value))
    ):
        raise ValueError(
            f"{label} resource value must be a finite non-negative number; "
            f"got {value!r}."
        )


def validate_cpu_granularity(
    *,
    environment_label: str,
    cpus: int | float | None,
    fractional_cpus: bool,
) -> None:
    _validate_resource_value("CPU", cpus)
    if cpus is None or fractional_cpus or isinstance(cpus, int) or cpus.is_integer():
        return
    raise ValueError(
        f"{environment_label} environment only supports whole CPU cores; "
        f"got cpus={cpus}."
    )


def validate_resource_values(
    *,
    cpu_enforcement_policy: ResourceMode,
    memory_enforcement_policy: ResourceMode,
    cpus: int | float | None,
    memory_mb: int | None,
) -> None:
    checks = (
        ("CPU", cpu_enforcement_policy, cpus),
        ("memory", memory_enforcement_policy, memory_mb),
    )
    for label, mode, value in checks:
        _validate_resource_value(label, value)
        if mode in (ResourceMode.AUTO, ResourceMode.IGNORE):
            continue
        if value is None:
            raise ValueError(
                f"{label} resource mode '{mode.value}' requires a task value "
                "or numeric override."
            )
