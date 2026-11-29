import asyncio
from pathlib import Path
from typing import Any, override

from harbor.agents.base import BaseAgent
from harbor.environments.base import BaseEnvironment
from harbor.environments.seat import SeatEnvironment
from harbor.models.agent.context import AgentContext

from ... import native_evidence as e
from ..visibility.seat_command import CommandSeat
from . import aec_games as games

BOUND: dict[str, CommandSeat] = {}
NAME = "seatlab-live-farama-player"
SCHEMA = "seatlab.native-game-command-seat/v1"


async def rpc(environment: SeatEnvironment, command: str, timeout: int) -> e.Record:
    result = await environment.exec(command=command, timeout_sec=timeout)
    text = result.stdout
    if result.return_code != 0 or not isinstance(text, str) or len(text) > 8192:
        raise ValueError("native role RPC failed")
    return e.strict_object(text.encode("utf-8"), "private seat RPC")


class LivePlayer(BaseAgent):
    def __init__(
        self,
        logs_dir: Path,
        model_name: str | None = None,
        *,
        role: str,
        game: str,
        **kwargs: Any,
    ) -> None:
        if (
            game not in games.ROLES
            or role not in games.ROLES[game]
            or model_name is not None
            or kwargs.get("extra_env")
        ):
            raise ValueError("invalid live game participant")
        super().__init__(logs_dir=logs_dir, model_name=None, **kwargs)
        self.game = game
        self.role = role
        self.started = False

    @staticmethod
    @override
    def name() -> str:
        return NAME

    @override
    def version(self) -> str:
        return "1.0.0"

    @override
    async def setup(self, environment: BaseEnvironment) -> None:
        if (
            not isinstance(environment, SeatEnvironment)
            or environment.service != self.role
            or self.role not in BOUND
        ):
            raise ValueError("missing host command or incorrect native role")

    @override
    async def run(
        self, instruction: str, environment: BaseEnvironment, context: AgentContext
    ) -> None:
        await self.setup(environment)
        if self.started or not isinstance(environment, SeatEnvironment):
            raise ValueError("expected one native participant")
        self.started = True
        role = self.role
        limit = 25 if self.game == games.MPE else 5
        moves: list[list[str | int]] = []
        for counter in range(limit + 1):
            frame = await rpc(environment, "seat-turn observe", 170)
            if frame == {"status": "closed"}:
                e.require(bool(moves), "game closed before participant acted")
                context.metadata = {
                    "schema": SCHEMA,
                    "role": role,
                    "closed": True,
                    "moves": moves,
                }
                return
            e.require(
                counter < limit
                and frame.keys() == {"turn", "frame"}
                and type(frame["turn"]) is int
                and frame["turn"] == counter,
                "unexpected private turn index",
            )
            view = frame["frame"]
            e.require(
                isinstance(view, dict)
                and view.keys()
                == {"schema", "game", "seat", "observation", "legal_actions"}
                and view["schema"] == games.SCHEMA
                and view["game"] == games.GAME_NAMES[self.game]
                and view["seat"] == role,
                "unexpected private game frame",
            )
            legal = view["legal_actions"]
            e.require(
                type(legal) is list
                and 1 <= len(legal) <= 9
                and all(type(x) is int and 0 <= x <= 8 for x in legal)
                and len(set(legal)) == len(legal),
                "invalid native action space",
            )
            wire = games.wire(view)
            raw = await asyncio.to_thread(BOUND[role], wire.decode("ascii"))
            action, pin = games.action_reply(raw, wire, legal)
            ack = await rpc(environment, f"seat-turn act {action}", 15)
            e.require(
                e.same(ack, {"status": "accepted", "turn": counter}),
                "native game did not acknowledge the action",
            )
            moves.append([pin, action])
        raise ValueError("native player exceeded its turn limit")
