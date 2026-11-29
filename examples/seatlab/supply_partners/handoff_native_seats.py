import logging
import re
from pathlib import Path
from typing import Any, ClassVar, override

from harbor.agents.base import BaseAgent
from harbor.environments.base import BaseEnvironment
from harbor.environments.seat import SeatEnvironment
from harbor.models.agent.context import AgentContext

from ..seat_agent import _Unmeasured
from . import direct, handoff_tape


class _RecordedSeat(BaseAgent):
    _role: ClassVar[str]

    def __init__(
        self,
        logs_dir: Path,
        model_name: str | None = None,
        *,
        expected_view_pin: str,
        action: dict[str, Any],
        ticket: str,
        logger: logging.Logger | None = None,
        extra_env: dict[str, str] | None = None,
    ) -> None:
        if model_name is not None or (
            extra_env is not None and (type(extra_env) is not dict or extra_env)
        ):
            raise ValueError("recorded seats take no model or environment variables")
        if not isinstance(ticket, str) or not direct._TICKET.fullmatch(ticket):
            raise ValueError("invalid recorded seat ticket")
        if not isinstance(expected_view_pin, str) or not re.fullmatch(
            r"sha256:[0-9a-f]{64}", expected_view_pin
        ):
            raise ValueError("invalid recorded view pin")
        if type(action) is not dict:
            raise ValueError("invalid recorded action")
        try:
            self._action = direct._action(direct._json(action), self._role)
        except (TypeError, ValueError, RuntimeError):
            raise ValueError("invalid recorded action") from None
        self._action_pin = handoff_tape.pin(self._action)
        self._expected_view_pin = expected_view_pin
        self._ticket = ticket
        self._started = False
        super().__init__(logs_dir=logs_dir, model_name=None, logger=logger)

    @override
    def version(self) -> str:
        return "1.0.0"

    def _check_seat(self, environment: BaseEnvironment) -> SeatEnvironment:
        if (
            not isinstance(environment, SeatEnvironment)
            or environment.service != self._role
            or self.session_id != f"{self._ticket}__{self._role}"
        ):
            raise _Unmeasured("invalid recorded seat binding")
        return environment

    @override
    async def setup(self, environment: BaseEnvironment) -> None:
        self._check_seat(environment)

    @override
    async def run(
        self, instruction: str, environment: BaseEnvironment, context: AgentContext
    ) -> None:
        metadata = {
            "source": "frozen_action_replay",
            "role": self._role,
            "phase": "checking_binding",
        }
        context.metadata = metadata
        if self._started:
            metadata["phase"] = "already_started"
            raise _Unmeasured("recorded seat already started")
        self._started = True
        try:
            seat = self._check_seat(environment)
            metadata["phase"] = "waiting_view"
            view = await direct._view(seat, self._role)
            view_pin = handoff_tape.pin(view)
            if view_pin != self._expected_view_pin:
                metadata["phase"] = "view_mismatch"
                raise _Unmeasured("recorded view pin mismatch")
            metadata["phase"] = "submission_pending"
            receipt = await direct._request(
                seat, direct._ACTIONS[self._role], self._action
            )
            if receipt.keys() != {"ok"} or receipt["ok"] is not True:
                metadata["phase"] = "submission_rejected"
                raise _Unmeasured("recorded action rejected")
        except Exception:
            raise _Unmeasured(f"recorded seat failed: {metadata['phase']}") from None
        context.metadata = {
            "source": "frozen_action_replay",
            "role": self._role,
            "phase": "submitted",
            "view_pin": view_pin,
            "action_pin": self._action_pin,
        }


class RecordedOrders(_RecordedSeat):
    _role = "orders"

    @staticmethod
    @override
    def name() -> str:
        return "seatlab-recorded-orders"


class RecordedRoutes(_RecordedSeat):
    _role = "routes"

    @staticmethod
    @override
    def name() -> str:
        return "seatlab-recorded-routes"
