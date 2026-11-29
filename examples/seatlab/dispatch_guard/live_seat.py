import asyncio
from pathlib import Path
from typing import Any, override

from harbor.agents.base import BaseAgent
from harbor.environments.base import BaseEnvironment
from harbor.environments.seat import SeatEnvironment
from harbor.models.agent.context import AgentContext

from .. import capsule, seat_agent
from ..visibility.seat_command import CommandSeat, load_commands
from . import action

ROLES = ("inventory", "dispatch")
_COMMANDS: dict[str, CommandSeat] = {}
SCHEMA = "seatlab.dispatch-commit/v1"


def bind(config: Path) -> None:
    if _COMMANDS:
        raise ValueError("seat commands already bound in this process")
    _COMMANDS.update(zip(ROLES, load_commands(config, roles=ROLES), strict=True))


def prompt(role: str, view: dict[str, Any]) -> str:
    seat_agent._checked_view(view, role)
    return seat_agent._RULES[role] + "\n" + capsule.encode_view(view).decode("ascii")


class LiveSeat(BaseAgent):
    def __init__(
        self,
        logs_dir: Path,
        model_name: str | None = None,
        *,
        role: str,
        guarded: bool,
        episodes: int,
        trust_current_reports: bool = False,
        **kwargs: Any,
    ) -> None:
        if (
            role not in ROLES
            or type(guarded) is not bool
            or (guarded and role != "dispatch")
            or type(trust_current_reports) is not bool
            or (trust_current_reports and (role != "dispatch" or guarded))
            or type(episodes) is not int
            or not 1 <= episodes <= 256
            or model_name is not None
            or kwargs.get("extra_env")
        ):
            raise ValueError("invalid command seat configuration")
        super().__init__(logs_dir=logs_dir, model_name=None, **kwargs)
        self._role, self._guarded, self._episodes = role, guarded, episodes
        self._trust_current_reports = trust_current_reports
        self._started = False

    @staticmethod
    @override
    def name() -> str:
        return "seatlab-dispatch-commit"

    @override
    def version(self) -> str:
        return "1.0.0"

    @override
    async def setup(self, environment: BaseEnvironment) -> None:
        if self._role not in _COMMANDS:
            raise ValueError("trusted host command not bound")

    @override
    async def run(
        self, instruction: str, environment: BaseEnvironment, context: AgentContext
    ) -> None:
        if self._started or not isinstance(environment, SeatEnvironment):
            raise ValueError("expected a fresh native participant")
        self._started = True
        role = self._role
        if environment.service != role:
            raise ValueError("participant does not own this native seat")
        view = await seat_agent._view(environment)
        text = prompt(role, view)
        if len(view["cases"]) != self._episodes:
            raise ValueError("unexpected number of shipments in seat view")
        digest = capsule.view_hash(view)
        meta: dict[str, Any] = {
            "schema": SCHEMA,
            "role": role,
            "guarded": self._guarded,
            "view_sha256": digest,
            "phase": "command_pending",
        }
        context.metadata = meta
        direct = action.route_current(view) if self._trust_current_reports else None
        if self._trust_current_reports:
            meta["decision_source"] = (
                "current_report_rule" if direct is not None else "seat_command"
            )
        if direct is not None:
            draft = direct
        else:
            reply = await asyncio.to_thread(_COMMANDS[role], text)
            draft = seat_agent._json_object(reply, "first seat command action")
        seat_agent._checked_submission(draft, role, self._episodes)
        submitted, changes = action.apply(view, draft) if self._guarded else (draft, [])
        meta.update(
            phase="submitting", draft=draft, submitted=submitted, changed=changes
        )
        context.metadata = meta
        status, body = await seat_agent._world_request(
            environment, "/submit", submitted, view_sha256=digest
        )
        ack = seat_agent._json_object(body, "native decision acknowledgment")
        if status != 200 or ack.keys() != {"accepted"} or ack["accepted"] is not True:
            raise ValueError("native world did not accept this committed decision")
        meta["phase"] = "committed"
        context.metadata = meta
