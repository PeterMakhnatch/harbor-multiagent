from __future__ import annotations

import importlib
import logging
from contextlib import AbstractAsyncContextManager
from pathlib import Path
from typing import Any, NamedTuple

from harbor.environments.base import BaseEnvironment
from harbor.environments.capabilities import EnvironmentResourceCapabilities
from harbor.environments.definition import (
    validate_environment_import_path,
    validate_environment_name,
    validate_environment_resources,
)
from harbor.environments.resource_policies import (
    validate_cpu_granularity,
    validate_resource_capabilities,
)
from harbor.environments.ssh import SSHAccess, StreamHandle
from harbor.models.environment_type import EnvironmentType
from harbor.models.task.config import EnvironmentConfig
from harbor.models.trial.config import EnvironmentConfig as TrialEnvironmentConfig
from harbor.models.trial.config import ResourceMode
from harbor.models.trial.paths import TrialPaths
from harbor.utils import import_path as import_path_utils


class _EnvEntry(NamedTuple):
    module: str
    class_name: str
    pip_extra: str | None


# Registry of built-in environment types.  Modules are imported lazily so
# that vendor SDKs (daytona, e2b, modal, …) are only pulled in when the
# corresponding environment is actually requested.
_ENVIRONMENT_REGISTRY: dict[EnvironmentType, _EnvEntry] = {
    EnvironmentType.APPLE_CONTAINER: _EnvEntry(
        "harbor.environments.apple_container",
        "AppleContainerEnvironment",
        None,
    ),
    EnvironmentType.DOCKER: _EnvEntry(
        "harbor.environments.docker.docker",
        "DockerEnvironment",
        None,
    ),
    EnvironmentType.SBX: _EnvEntry(
        "harbor.environments.sbx", "DockerSandboxesEnvironment", "sbx"
    ),
    EnvironmentType.PODMAN: _EnvEntry(
        "harbor.environments.podman",
        "PodmanEnvironment",
        None,
    ),
    EnvironmentType.DAYTONA: _EnvEntry(
        "harbor.environments.daytona",
        "DaytonaEnvironment",
        "daytona",
    ),
    EnvironmentType.E2B: _EnvEntry(
        "harbor.environments.e2b",
        "E2BEnvironment",
        "e2b",
    ),
    EnvironmentType.GKE: _EnvEntry(
        "harbor.environments.gke",
        "GKEEnvironment",
        "gke",
    ),
    EnvironmentType.ACK: _EnvEntry(
        "harbor.environments.ack",
        "ACKEnvironment",
        None,
    ),
    EnvironmentType.EC2: _EnvEntry(
        "harbor.environments.ec2",
        "EC2Environment",
        "ec2",
    ),
    EnvironmentType.OPENSHIFT: _EnvEntry(
        "harbor.environments.openshift",
        "OpenshiftEnvironment",
        None,
    ),
    EnvironmentType.ISLO: _EnvEntry(
        "harbor.environments.islo",
        "IsloEnvironment",
        "islo",
    ),
    EnvironmentType.MODAL: _EnvEntry(
        "harbor.environments.modal",
        "ModalEnvironment",
        "modal",
    ),
    EnvironmentType.RUNLOOP: _EnvEntry(
        "harbor.environments.runloop",
        "RunloopEnvironment",
        "runloop",
    ),
    EnvironmentType.LANGSMITH: _EnvEntry(
        "harbor.environments.langsmith",
        "LangSmithEnvironment",
        "langsmith",
    ),
    EnvironmentType.NOVITA: _EnvEntry(
        "harbor.environments.novita",
        "NovitaEnvironment",
        "novita",
    ),
    EnvironmentType.SINGULARITY: _EnvEntry(
        "harbor.environments.singularity",
        "SingularityEnvironment",
        None,
    ),
    EnvironmentType.TENSORLAKE: _EnvEntry(
        "harbor.environments.tensorlake",
        "TensorLakeEnvironment",
        "tensorlake",
    ),
    EnvironmentType.CWSANDBOX: _EnvEntry(
        "harbor.environments.cwsandbox",
        "CWSandboxEnvironment",
        "cwsandbox",
    ),
    EnvironmentType.USE_COMPUTER: _EnvEntry(
        "harbor.environments.use_computer",
        "UseComputerEnvironment",
        "use-computer",
    ),
    EnvironmentType.CUA_CLOUD: _EnvEntry(
        "harbor.environments.cua_cloud",
        "CuaCloudEnvironment",
        "cua",
    ),
    EnvironmentType.BLAXEL: _EnvEntry(
        "harbor.environments.blaxel",
        "BlaxelEnvironment",
        "blaxel",
    ),
    EnvironmentType.OPENSANDBOX: _EnvEntry(
        "harbor.environments.opensandbox",
        "OpenSandboxEnvironment",
        "opensandbox",
    ),
    EnvironmentType.BEAM: _EnvEntry(
        "harbor.environments.beam",
        "BeamEnvironment",
        "beam",
    ),
    EnvironmentType.SKYPILOT: _EnvEntry(
        "harbor.environments.skypilot",
        "SkypilotEnvironment",
        "skypilot",
    ),
    EnvironmentType.HF_SANDBOX: _EnvEntry(
        "harbor.environments.hf_sandbox",
        "HFSandboxEnvironment",
        "hf-sandbox",
    ),
    EnvironmentType.HYPERBROWSER: _EnvEntry(
        "harbor.environments.hyperbrowser",
        "HyperbrowserEnvironment",
        "hyperbrowser",
    ),
    EnvironmentType.VERCEL: _EnvEntry(
        "harbor.environments.vercel",
        "VercelSandboxEnvironment",
        "vercel",
    ),
    EnvironmentType.RUNTA: _EnvEntry(
        "harbor.environments.runta",
        "RuntaEnvironment",
        "runta",
    ),
    EnvironmentType.PRIME: _EnvEntry(
        "harbor.environments.prime",
        "PrimeEnvironment",
        "prime",
    ),
    EnvironmentType.KATA: _EnvEntry(
        "harbor.environments.kata",
        "KataEnvironment",
        None,
    ),
    EnvironmentType.MOSAIC: _EnvEntry(
        "harbor.environments.mosaic",
        "MosaicEnvironment",
        "mosaic",
    ),
    EnvironmentType.SMOL: _EnvEntry(
        "harbor.environments.smol",
        "SmolEnvironment",
        "smol",
    ),
    EnvironmentType.SAIL: _EnvEntry(
        "harbor.environments.sail",
        "SailEnvironment",
        "sail",
    ),
    EnvironmentType.KERNEL: _EnvEntry(
        "harbor.environments.kernel",
        "KernelEnvironment",
        "kernel",
    ),
    EnvironmentType.SNOWFLAKE: _EnvEntry(
        "harbor.environments.snowflake",
        "SnowflakeSandboxEnvironment",
        "snowflake",
    ),
    EnvironmentType.BOXD: _EnvEntry(
        "harbor.environments.boxd",
        "BoxdEnvironment",
        "boxd",
    ),
    EnvironmentType.SUPERSERVE: _EnvEntry(
        "harbor.environments.superserve",
        "SuperserveEnvironment",
        "superserve",
    ),
    EnvironmentType.ACA_SANDBOX: _EnvEntry(
        "harbor.environments.aca_sandbox",
        "ACASandboxEnvironment",
        "aca-sandbox",
    ),
}


def _require_environment_class(symbol: Any, label: str) -> type[BaseEnvironment]:
    if not isinstance(symbol, type):
        raise TypeError(f"{label} must be a class")
    if not issubclass(symbol, BaseEnvironment):
        raise TypeError(f"{label} must subclass BaseEnvironment")
    return symbol


def _load_environment_class(env_type: EnvironmentType | str) -> type[BaseEnvironment]:
    """Lazily import and return the environment class for *env_type*."""
    error = "Unsupported environment type; use a registered environment name."
    if not isinstance(env_type, str):
        raise ValueError(error)
    try:
        env_type = EnvironmentType(env_type)
    except ValueError:
        raise ValueError(error) from None
    entry = _ENVIRONMENT_REGISTRY.get(env_type)
    if entry is None:
        raise ValueError(error)

    try:
        module = importlib.import_module(entry.module)
    except ImportError:
        if entry.pip_extra is not None:
            raise ImportError(
                f"The '{env_type.value}' environment requires extra dependencies. "
                f"Install them with:\n"
                f"  pip install 'harbor[{entry.pip_extra}]'\n"
                f"  uv tool install 'harbor[{entry.pip_extra}]'\n"
                f"Or install all cloud environments with 'harbor[cloud]'."
            ) from None
        raise ImportError(
            f"Failed to import module for the '{env_type.value}' environment"
        ) from None
    except Exception:
        raise ValueError(
            f"Failed to initialize the '{env_type.value}' environment module"
        ) from None

    try:
        symbol = getattr(module, entry.class_name)
    except Exception:
        raise ImportError(
            f"Failed to resolve class for the '{env_type.value}' environment"
        ) from None
    return _require_environment_class(symbol, f"Environment '{env_type.value}'")


def _validate_options_mapping(kwargs: Any) -> None:
    if not isinstance(kwargs, dict) or any(not isinstance(key, str) for key in kwargs):
        raise ValueError("Environment kwargs must be a dictionary with string keys")


def _validate_common_options(kwargs: dict[str, Any]) -> None:
    for option in ("auto_mounting", "suppress_override_warnings"):
        if option in kwargs and not isinstance(kwargs[option], bool):
            raise ValueError(f"Invalid kwargs: {option} must be a boolean")


def _validate_resource_policy(value: Any, field: str) -> ResourceMode:
    if not isinstance(value, str):
        raise ValueError(f"Invalid {field}; use a supported resource mode")
    try:
        return ResourceMode(value)
    except ValueError:
        raise ValueError(f"Invalid {field}; use a supported resource mode") from None


def _validate_resource_overrides(kwargs: dict[str, Any]) -> None:
    validate_environment_resources(
        cpus=kwargs.get("override_cpus"),
        memory_mb=kwargs.get("override_memory_mb"),
        storage_mb=kwargs.get("override_storage_mb"),
        gpus=kwargs.get("override_gpus"),
    )


def _validate_constructor_inputs(
    environment_name: str,
    task_env_config: EnvironmentConfig,
    kwargs: dict[str, Any],
) -> None:
    validate_environment_name(environment_name)
    validate_environment_resources(
        cpus=task_env_config.cpus,
        memory_mb=task_env_config.memory_mb,
        storage_mb=task_env_config.storage_mb,
        gpus=task_env_config.gpus,
    )
    _validate_resource_overrides(kwargs)
    for field in ("cpu_enforcement_policy", "memory_enforcement_policy"):
        if field in kwargs:
            _validate_resource_policy(kwargs[field], field)
    _validate_common_options(kwargs)


class EnvironmentFactory:
    @classmethod
    def registered_names(cls) -> list[str]:
        """Built-in environment names accepted by ``--env``, without loading SDKs."""
        return sorted(
            environment_type.value for environment_type in _ENVIRONMENT_REGISTRY
        )

    @classmethod
    def validate_options(cls, config: TrialEnvironmentConfig) -> None:
        _validate_options_mapping(config.kwargs)
        _validate_common_options(config.kwargs)
        environment_class = cls.get_environment_class(config.type, config.import_path)
        environment_class.parse_options(config.kwargs)

    @classmethod
    def get_environment_class(
        cls,
        environment_type: EnvironmentType | None = None,
        import_path: str | None = None,
    ) -> type[BaseEnvironment]:
        if import_path is not None:
            validate_environment_import_path(import_path)
            try:
                symbol = import_path_utils.import_symbol(import_path)
            except Exception as exc:
                if isinstance(exc, ValueError) and isinstance(
                    exc.__cause__, AttributeError
                ):
                    raise ValueError(
                        "Imported module has no class for the environment"
                    ) from None
                raise ValueError(
                    "Failed to import module for the environment import_path"
                ) from None
            return _require_environment_class(symbol, "Imported environment")
        if environment_type is None:
            raise ValueError("An environment type or import_path is required")
        return _load_environment_class(environment_type)

    @classmethod
    def connect_ssh(
        cls, handle: StreamHandle
    ) -> AbstractAsyncContextManager[SSHAccess]:
        environment_class = _load_environment_class(handle.provider)
        return environment_class.connect_ssh(handle)

    @classmethod
    def create_environment(
        cls,
        type: EnvironmentType,
        environment_dir: Path,
        environment_name: str,
        session_id: str,
        trial_paths: TrialPaths,
        task_env_config: EnvironmentConfig,
        logger: logging.Logger | None = None,
        **kwargs,
    ) -> BaseEnvironment:
        _validate_constructor_inputs(environment_name, task_env_config, kwargs)
        environment_class = cls.get_environment_class(type)

        return environment_class(
            environment_dir=environment_dir,
            environment_name=environment_name,
            session_id=session_id,
            trial_paths=trial_paths,
            task_env_config=task_env_config,
            logger=logger,
            **kwargs,
        )

    @classmethod
    def run_preflight(
        cls,
        type: EnvironmentType | None,
        import_path: str | None = None,
        kwargs: dict[str, Any] | None = None,
    ) -> None:
        """Run the environment's options and credential preflight hook."""
        if kwargs is not None:
            _validate_options_mapping(kwargs)
            _validate_common_options(kwargs)
        if type is None and import_path is None:
            return

        env_class = cls.get_environment_class(type, import_path)
        env_class.preflight(kwargs=kwargs)

    @classmethod
    def resource_capabilities(
        cls,
        type: EnvironmentType | None,
        import_path: str | None = None,
    ) -> EnvironmentResourceCapabilities | None:
        if type is None and import_path is None:
            return None

        env_class = cls.get_environment_class(type, import_path)
        capabilities = env_class.resource_capabilities()
        if capabilities is not None and not isinstance(
            capabilities, EnvironmentResourceCapabilities
        ):
            raise TypeError(
                "Environment resource_capabilities must return "
                "EnvironmentResourceCapabilities or None"
            )
        return capabilities

    @classmethod
    def validate_resource_policies(cls, config: TrialEnvironmentConfig) -> None:
        validate_environment_resources(
            cpus=config.override_cpus,
            memory_mb=config.override_memory_mb,
            storage_mb=config.override_storage_mb,
            gpus=config.override_gpus,
        )
        cpu_policy = _validate_resource_policy(
            config.cpu_enforcement_policy, "cpu_enforcement_policy"
        )
        memory_policy = _validate_resource_policy(
            config.memory_enforcement_policy, "memory_enforcement_policy"
        )
        resource_capabilities = cls.resource_capabilities(
            config.type, config.import_path
        )
        if config.type is None and config.import_path is None:
            return

        environment_label = (
            EnvironmentType(config.type).value
            if config.import_path is None and config.type is not None
            else "Custom"
        )
        if resource_capabilities is not None:
            validate_resource_capabilities(
                environment_label=environment_label,
                resource_capabilities=resource_capabilities,
                cpu_enforcement_policy=cpu_policy,
                memory_enforcement_policy=memory_policy,
            )
        if cpu_policy != ResourceMode.IGNORE:
            try:
                validate_cpu_granularity(
                    environment_label=environment_label,
                    cpus=config.override_cpus,
                    fractional_cpus=(
                        resource_capabilities is not None
                        and resource_capabilities.fractional_cpus
                    ),
                )
            except ValueError as exc:
                raise ValueError(f"Invalid override_cpus: {exc}") from None

    @classmethod
    def create_environment_from_import_path(
        cls,
        import_path: str,
        environment_dir: Path,
        environment_name: str,
        session_id: str,
        trial_paths: TrialPaths,
        task_env_config: EnvironmentConfig,
        logger: logging.Logger | None = None,
        **kwargs,
    ) -> BaseEnvironment:
        """
        Create an environment from an import path.

        Args:
            import_path (str): The import path of the environment. In the format
                'module.path:ClassName'.

        Returns:
            BaseEnvironment: The created environment.

        Raises:
            ValueError: If the import path is invalid.
        """
        _validate_constructor_inputs(environment_name, task_env_config, kwargs)
        environment_class = cls.get_environment_class(import_path=import_path)
        return environment_class(
            environment_dir=environment_dir,
            environment_name=environment_name,
            session_id=session_id,
            trial_paths=trial_paths,
            task_env_config=task_env_config,
            logger=logger,
            **kwargs,
        )

    @classmethod
    def create_environment_from_config(
        cls,
        config: TrialEnvironmentConfig,
        environment_dir: Path,
        environment_name: str,
        session_id: str,
        trial_paths: TrialPaths,
        task_env_config: EnvironmentConfig,
        logger: logging.Logger | None = None,
        **kwargs,
    ) -> BaseEnvironment:
        """
        Create an environment from an environment configuration.

        Args:
            config (TrialEnvironmentConfig): The configuration of the environment.

        Returns:
            BaseEnvironment: The created environment.

        Raises:
            ValueError: If the configuration is invalid.
        """
        _validate_options_mapping(config.kwargs)
        env_constructor_kwargs = {
            "stream": config.stream,
            "override_cpus": config.override_cpus,
            "override_memory_mb": config.override_memory_mb,
            "override_storage_mb": config.override_storage_mb,
            "override_gpus": config.override_gpus,
            "override_tpu": config.override_tpu,
            "persistent_env": config.env,
            "extra_docker_compose": config.extra_docker_compose,
            **config.kwargs,
            **kwargs,
        }
        if config.cpu_enforcement_policy != ResourceMode.AUTO:
            env_constructor_kwargs["cpu_enforcement_policy"] = (
                config.cpu_enforcement_policy
            )
        if config.memory_enforcement_policy != ResourceMode.AUTO:
            env_constructor_kwargs["memory_enforcement_policy"] = (
                config.memory_enforcement_policy
            )

        # Constructors validate the effective provider options after overrides
        # are merged and runtime inputs are bound. Job and preflight paths
        # validate the saved config separately before resolving tasks.
        if config.import_path is not None:
            if env_constructor_kwargs["stream"]:
                raise ValueError(
                    "Stream mode does not yet support import-path environments. "
                    "Use a built-in environment with stream support."
                )
            return cls.create_environment_from_import_path(
                config.import_path,
                environment_dir=environment_dir,
                environment_name=environment_name,
                session_id=session_id,
                trial_paths=trial_paths,
                task_env_config=task_env_config,
                logger=logger,
                **env_constructor_kwargs,
            )
        elif config.type is not None:
            return cls.create_environment(
                type=config.type,
                environment_dir=environment_dir,
                environment_name=environment_name,
                session_id=session_id,
                trial_paths=trial_paths,
                task_env_config=task_env_config,
                logger=logger,
                **env_constructor_kwargs,
            )
        else:
            raise ValueError(
                "At least one of environment type or import_path must be set."
            )
