import json
from collections.abc import Mapping
from pathlib import Path
from typing import override

from harbor.agents.base import BaseAgent
from harbor.environments.base import BaseEnvironment
from harbor.models.agent.context import AgentContext
from harbor.systems.base import AgentSystem
from harbor.systems.models import AgentRecord, SystemInfo, SystemResult
from harbor.utils.path_safety import validate_output_path


class SingleAgentSystem(AgentSystem):
    def __init__(self, agent: BaseAgent) -> None:
        self._agent = agent

    @staticmethod
    @override
    def name() -> str:
        return "single"

    @override
    def info(self) -> SystemInfo:
        return SystemInfo(name=self._agent.name(), version=self._agent.version())

    @override
    async def setup(self, environment: BaseEnvironment) -> None:
        await self._agent.setup(environment)

    @override
    async def run(
        self,
        instruction: str,
        environment: BaseEnvironment,
        context: AgentContext,
    ) -> SystemResult:
        await self._agent.run(
            instruction=instruction, environment=environment, context=context
        )
        record = AgentRecord(
            name="main", trajectory_path="agent/trajectory.json", agent_result=context
        )
        return SystemResult(agents={"main": record})


def write_multi_agent_root_trajectory(
    trial_dir: Path, agent_records: Mapping[str, AgentRecord]
) -> Path:
    references = [
        {"trajectory_path": record.trajectory_path, "agent": record.name}
        for _, record in sorted(agent_records.items())
    ]
    output = trial_dir / "agent" / "trajectory.json"
    validate_output_path(output, trial_dir)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(
        json.dumps({"subagent_trajectory_ref": references}, indent=2) + "\n",
        encoding="utf-8",
    )
    return output
