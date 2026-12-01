import importlib
from typing import Any

from harbor.agents.base import BaseAgent
from harbor.systems.base import AgentSystem
from harbor.systems.models import SystemConfig
from harbor.systems.single import SingleAgentSystem


def import_object(import_path: str) -> Any:
    module_name, _, attribute = import_path.partition(":")
    if not attribute.isidentifier() or not all(
        map(str.isidentifier, module_name.split("."))
    ):
        raise ValueError(f"Invalid import path: {import_path!r}")
    return getattr(importlib.import_module(module_name), attribute)


def create_agent_system(
    config: SystemConfig, *, single_agent: BaseAgent | None = None, **kwargs: Any
) -> AgentSystem:
    if config.import_path is None:
        if config.name != "single":
            raise ValueError(f"No import path for system: {config.name}")
        if single_agent is None:
            raise ValueError("The single system requires single_agent")
        return SingleAgentSystem(single_agent)
    target = import_object(config.import_path)
    if not isinstance(target, type) or not issubclass(target, AgentSystem):
        raise TypeError(f"Not an AgentSystem class: {config.import_path}")
    return target(**(config.kwargs | kwargs))


class SystemRegistry:
    create = staticmethod(create_agent_system)
