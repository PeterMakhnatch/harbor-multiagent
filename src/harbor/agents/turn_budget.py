from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from harbor.agents.options import AgentOptions


class AgentTurnLimitExceededError(Exception):
    def __init__(self, max_turns: int, turns_used: int) -> None:
        self.max_turns = max_turns
        self.turns_used = turns_used
        super().__init__(f"Agent turn limit exceeded ({turns_used}/{max_turns} turns)")


def _positive_limit(value: object, source: str) -> int:
    if not isinstance(value, int) or isinstance(value, bool) or value <= 0:
        raise ValueError(f"{source} must be a positive integer")
    return value


def parse_max_turns(value: object, *, source: str = "max_turns") -> int:
    if isinstance(value, str) and value.isascii() and value.isdecimal():
        value = int(value, 10)
    return _positive_limit(value, source)


def _check_turn_count(value: object, name: str) -> None:
    if not isinstance(value, int) or isinstance(value, bool) or value < 0:
        raise ValueError(f"{name} must be a non-negative integer")


@dataclass
class TurnBudget:
    max_turns: int
    turns_used: int = 0

    def __post_init__(self) -> None:
        _positive_limit(self.max_turns, "max_turns")
        _check_turn_count(self.turns_used, "turns_used")

    @property
    def remaining(self) -> int:
        return max(0, self.max_turns - self.turns_used)

    @property
    def exhausted(self) -> bool:
        return self.turns_used >= self.max_turns

    def consume(self, turns: int = 1) -> int:
        """Charge turns atomically and return the remaining budget."""
        _check_turn_count(turns, "turns")
        new_used = self.turns_used + turns
        if new_used > self.max_turns:
            raise AgentTurnLimitExceededError(
                max_turns=self.max_turns, turns_used=new_used
            )
        self.turns_used = new_used
        return self.remaining


def resolve_max_turns(
    options: AgentOptions | None,
    *,
    env: Mapping[str, str] | None = None,
    env_var: str = "HARBOR_MAX_TURNS",
) -> int | None:
    if options is not None and options.max_turns is not None:
        return _positive_limit(options.max_turns, "max_turns")
    if env is not None:
        value = env.get(env_var, "").strip()
        if value:
            return parse_max_turns(value, source=env_var)
    return None
