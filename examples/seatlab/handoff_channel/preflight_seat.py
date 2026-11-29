from hashlib import sha256
from pathlib import Path
from typing import Any, override

from harbor.agents.base import BaseAgent
from harbor.environments.base import BaseEnvironment
from harbor.environments.seat import SeatEnvironment
from harbor.models.agent.context import AgentContext

from .. import seat_agent as transport
from .panel import packet
from .preflight import BAYS, CHANNELS


class MappedDispatch(BaseAgent):
    def __init__(
        self,
        logs_dir: Path,
        model_name: str | None = None,
        *,
        mapping: str,
        **kwargs: Any,
    ) -> None:
        if mapping not in CHANNELS or model_name is not None or kwargs.get("extra_env"):
            raise ValueError(
                "a mapping control requires a known schema, no model and no environment"
            )
        self._mapping = mapping
        self._started = False
        super().__init__(logs_dir=logs_dir, model_name=None, **kwargs)

    @staticmethod
    @override
    def name() -> str:
        return "seatlab-dispatch-mapping-control"

    @override
    def version(self) -> str:
        return "1.0.0"

    @override
    async def setup(self, environment: BaseEnvironment) -> None:
        if (
            not isinstance(environment, SeatEnvironment)
            or environment.service != "dispatch"
        ):
            raise ValueError("the mapping control requires the dispatch seat")

    @override
    async def run(
        self, instruction: str, environment: BaseEnvironment, context: AgentContext
    ) -> None:
        if (
            self._started
            or not isinstance(environment, SeatEnvironment)
            or environment.service != "dispatch"
        ):
            raise ValueError("the mapping control needs one fresh dispatch seat")
        self._started = True
        view = await transport._view(environment)
        rows = transport._checked_view(view, "dispatch")
        if view["condition"] != "fresh" or len(rows) != 1:
            raise ValueError("mapping controls run on one fresh order at a time")
        row = rows[0]
        if self._mapping == "drop":
            options = row["utilities"]
        else:
            labels = "".join(row["messages"][0]["available"])
            options = labels.translate(str.maketrans(BAYS, self._mapping))
        bay = max(options, key=row["utilities"].__getitem__)
        action = {"rows": [{"id": row["id"], "bay": bay}]}
        pin = sha256(packet(view)).hexdigest()
        status, raw = await transport._world_request(
            environment, "/submit", action, view_sha256=pin
        )
        if status != 200 or transport._json_object(raw, "dispatcher submission") != {
            "accepted": True
        }:
            raise ValueError("the world did not acknowledge the mapped decision")
        context.n_input_tokens = context.n_output_tokens = context.n_cache_tokens = 0
        context.cost_usd = 0.0
        context.metadata = {
            "protocol": "seatlab.dispatch-mapping/v1",
            "view_sha256": pin,
        }
