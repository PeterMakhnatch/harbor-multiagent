import json
import re
import shlex
from pathlib import Path
from typing import Any, override

from harbor.agents.base import BaseAgent
from harbor.environments.base import BaseEnvironment
from harbor.environments.seat import SeatEnvironment
from harbor.models.agent.context import AgentContext

from . import aec_games as games


class RecordedPlayer(BaseAgent):
    def __init__(
        self,
        logs_dir: Path,
        model_name: str | None = None,
        *,
        role: str,
        moves: list[list[str | int]],
        **kwargs: Any,
    ):
        if (
            model_name is not None
            or kwargs.get("extra_env")
            or role not in {r for roles in games.ROLES.values() for r in roles}
            or type(moves) is not list
            or not 1 <= len(moves) <= 25
        ):
            raise ValueError("invalid playback participant registration")
        if not all(
            type(x) is list
            and len(x) == 2
            and type(x[0]) is str
            and re.fullmatch(r"sha256:[0-9a-f]{64}", x[0])
            and type(x[1]) is int
            and 0 <= x[1] < 9
            for x in moves
        ):
            raise ValueError("invalid registered role move")
        super().__init__(logs_dir=logs_dir, model_name=None, **kwargs)
        self.role = role
        self.moves = moves
        self.started = False

    @staticmethod
    @override
    def name() -> str:
        return "seatlab-recorded-farama-player"

    @override
    def version(self) -> str:
        return "1.0.0"

    @override
    async def setup(self, environment: BaseEnvironment) -> None:
        if (
            not isinstance(environment, SeatEnvironment)
            or environment.service != self.role
        ):
            raise ValueError("recorded player assigned to a different native seat")

    @override
    async def run(
        self, instruction: str, environment: BaseEnvironment, context: AgentContext
    ) -> None:
        await self.setup(environment)
        if self.started:
            raise ValueError("recorded player cannot start twice")
        self.started = True
        program = (
            Path(__file__).parent / "farama_runtime" / "tape_player.py"
        ).read_text()
        args = [
            "python3",
            "-IB",
            "-c",
            program,
            self.role,
            json.dumps(self.moves, separators=(",", ":")),
        ]
        result = await environment.exec(command=shlex.join(args), timeout_sec=360)
        if result.return_code != 0:
            raise ValueError("native seat rejected the tape, or failed to close")
        report = json.loads(result.stdout or "null")
        expected = {"role": self.role, "closed": True, "submitted": len(self.moves)}
        if games.wire(report) != games.wire(expected):
            raise ValueError(
                "native seat failed to acknowledge its exact recorded move count"
            )
        context.metadata = {
            "schema": "seatlab.native-role-playback/v1",
            **expected,
            "moves_sha256": games.digest(games.wire({"moves": self.moves})),
        }
