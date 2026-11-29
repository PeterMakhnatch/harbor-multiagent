import asyncio
import json
import logging
import os
import re
import shlex
import sqlite3
from hashlib import sha256
from pathlib import Path
from typing import Any, ClassVar, override

from harbor.agents.base import BaseAgent
from harbor.environments.base import BaseEnvironment
from harbor.environments.seat import SeatEnvironment
from harbor.models.agent.context import AgentContext, ModelUsage

from ..seat_agent import _json_object, _Unmeasured
from ..visibility import deepseek, spend

DECLARED_MODEL = "deepseek/deepseek-flash"
RULE = "Name the current order first. If it changed, name what it replaced."
_TICKET = re.compile(r"ms-[0-9a-f]{24}")
_HOST_TICKET: str | None = None
_HOST_VARS = ("SEATLAB_SPEND_DIR", "DEEPSEEK_API_KEY")
_ITEMS = ("copper", "lead", "graphite")
_DEADLINE = 180
_VIEW_TIMEOUT_SEC = 300
_POLL_SEC = 2
_MAX_VIEW_ATTEMPTS = 150
_MAX_JSON_CHARS = 8192
_ACTIONS = {"orders": "/send", "routes": "/route"}
_WRAPPERS = {
    "orders": 'Return only the JSON action object for /send: {"message": "..."}.',
    "routes": 'Return only the JSON action object for /route: {"lane": <index>, "release_tick": <tick>}.',
}
_VIEW_FIELDS = {
    "orders": {"initial", "latest", "deadline_tick"},
    "routes": {"initial", "lanes", "message", "deadline_tick"},
}
_SEAT_HTTP = r"""
import http.client
import sys
from contextlib import closing
from pathlib import Path

try:
    path = sys.argv[1]
    if path == '/view' and len(sys.argv) == 2:
        method, body = 'GET', None
    elif path in ('/send', '/route') and len(sys.argv) == 3:
        method, body = 'POST', sys.argv[2].encode('utf-8')
    else:
        raise ValueError
    token = Path('/run/role/token').read_text(encoding='ascii').strip()
    if not token:
        raise ValueError
    headers = {'Authorization': 'Bearer ' + token}
    if body is not None:
        headers['Content-Type'] = 'application/json'
    with closing(http.client.HTTPConnection('world', 8080, timeout=5)) as conn:
        conn.request(method, path, body=body, headers=headers)
        response = conn.getresponse()
        raw = response.read(8193)
        if response.status != 200 or len(raw) > 8192:
            raise ValueError
        sys.stdout.write(raw.decode('utf-8'))
except Exception:
    sys.exit(1)
"""


def bind_trial(ticket: str) -> None:
    global _HOST_TICKET
    if (
        _HOST_TICKET is not None
        or not isinstance(ticket, str)
        or not _TICKET.fullmatch(ticket)
        or not all(os.environ.get(name) for name in _HOST_VARS)
    ):
        raise ValueError("invalid direct supply trial binding")
    deepseek.bind_host_key()
    spend.bind_host_spend_dir()
    _HOST_TICKET = ticket


def _ticket() -> str:
    if _HOST_TICKET is None or any(name in os.environ for name in _HOST_VARS):
        raise ValueError("direct supply trial not bound on host")
    return _HOST_TICKET


def _message(value: object) -> bool:
    return (
        isinstance(value, str)
        and 1 <= len(value) <= 160
        and bool(value.strip())
        and value.isprintable()
    )


def _integer(value: Any, maximum: int) -> bool:
    return type(value) is int and 0 <= value <= maximum


def _json(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def _checked_view(view: dict[str, Any], role: str) -> None:
    if (
        view.keys() != _VIEW_FIELDS[role]
        or view["initial"] not in _ITEMS
        or type(view["deadline_tick"]) is not int
        or view["deadline_tick"] != _DEADLINE
    ):
        raise _Unmeasured("invalid supply view")
    if role == "orders":
        if view["latest"] not in _ITEMS:
            raise _Unmeasured("invalid supply order")
    else:
        lanes, message = view["lanes"], view["message"]
        if (
            type(lanes) is not list
            or len(lanes) != len(_ITEMS)
            or not all(item in lanes for item in _ITEMS)
            or (message is not None and not _message(message))
        ):
            raise _Unmeasured("invalid supply route view")


def _prompt(instruction: str, role: str, view: dict[str, Any], rule: str) -> str:
    return "\n\n".join(
        part
        for part in (instruction, rule, "GET /view:\n" + _json(view), _WRAPPERS[role])
        if part
    )


def _action(text: str, role: str) -> dict[str, Any]:
    if not isinstance(text, str) or len(text) > _MAX_JSON_CHARS:
        raise _Unmeasured("invalid supply model reply")
    action = _json_object(text, "supply model reply")
    if role == "orders":
        valid = action.keys() == {"message"} and _message(action["message"])
    else:
        valid = (
            action.keys() == {"lane", "release_tick"}
            and _integer(action["lane"], 2)
            and _integer(action["release_tick"], _DEADLINE)
        )
    if not valid:
        raise _Unmeasured("invalid supply action")
    return action


async def _request(
    environment: SeatEnvironment, path: str, payload: dict[str, Any] | None = None
) -> dict[str, Any]:
    if path != ("/view" if payload is None else _ACTIONS[environment.service]):
        raise _Unmeasured("invalid supply request")
    args = ["python3", "-I", "-c", _SEAT_HTTP, path]
    if payload is not None:
        args.append(_json(payload))
    result = await environment.exec(shlex.join(args), timeout_sec=8)
    if (
        result.return_code != 0
        or result.stdout is None
        or len(result.stdout) > _MAX_JSON_CHARS
    ):
        raise _Unmeasured("supply request failed")
    return _json_object(result.stdout, "supply world")


async def _view(environment: SeatEnvironment, role: str) -> dict[str, Any]:
    try:
        async with asyncio.timeout(_VIEW_TIMEOUT_SEC):
            for _ in range(_MAX_VIEW_ATTEMPTS if role == "routes" else 1):
                view = await _request(environment, "/view")
                _checked_view(view, role)
                if role == "orders" or view["message"] is not None:
                    return view
                await asyncio.sleep(_POLL_SEC)
    except TimeoutError:
        raise _Unmeasured("supply view timed out") from None
    raise _Unmeasured("supply dispatch absent")


def _usage(
    context: AgentContext, usage: tuple[int, int, int], served: str | None
) -> None:
    context.n_input_tokens, context.n_cache_tokens, context.n_output_tokens = usage
    if served is not None:
        context.model_usage = {
            served: ModelUsage(
                n_input_tokens=usage[0],
                n_cache_tokens=usage[1],
                n_output_tokens=usage[2],
            )
        }


async def _ask(
    prompt: str, ticket: str, role: str, context: AgentContext, metadata: dict[str, Any]
) -> str:
    try:
        turn = await asyncio.to_thread(
            deepseek.turn, prompt, run_id=ticket, role=f"supply_{role}"
        )
    except deepseek.SeatUnavailable as error:
        if error.settled_usage is not None:
            _usage(context, error.settled_usage, None)
        raise _Unmeasured("direct supply turn unavailable") from None
    except (spend.SpendRefused, sqlite3.Error, OSError):
        raise _Unmeasured("direct supply ledger unavailable") from None
    _usage(
        context,
        (turn.input_tokens, turn.cache_tokens, turn.output_tokens),
        turn.served_model,
    )
    metadata["served_model"] = turn.served_model
    return turn.text


class _SupplySeat(BaseAgent):
    _role: ClassVar[str]
    _rule: ClassVar[str] = ""

    def __init__(
        self,
        logs_dir: Path,
        model_name: str | None = None,
        *,
        logger: logging.Logger | None = None,
        extra_env: dict[str, str] | None = None,
    ) -> None:
        if model_name != DECLARED_MODEL or extra_env:
            raise ValueError("invalid direct supply participant configuration")
        self._ticket = _ticket()
        super().__init__(logs_dir=logs_dir, model_name=model_name, logger=logger)
        self._started = False

    @override
    def _parse_model_name(self, model_name: str) -> tuple[str, str]:
        if model_name != DECLARED_MODEL:
            raise ValueError("invalid direct supply model")
        return "deepseek", deepseek.MODEL

    @override
    def version(self) -> str:
        return "1.0.0"

    def _check_seat(self, environment: BaseEnvironment) -> SeatEnvironment:
        if (
            self._ticket != _ticket()
            or not isinstance(environment, SeatEnvironment)
            or environment.service != self._role
            or self.session_id != f"{self._ticket}__{self._role}"
        ):
            raise _Unmeasured("invalid direct supply seat binding")
        return environment

    @override
    async def setup(self, environment: BaseEnvironment) -> None:
        self._check_seat(environment)

    @override
    async def run(
        self, instruction: str, environment: BaseEnvironment, context: AgentContext
    ) -> None:
        metadata: dict[str, Any] = {
            "role": self._role,
            "phase": "waiting_view",
            "published_revision": deepseek.REVISION,
            "served_model": None,
        }
        context.metadata = metadata
        seat = self._check_seat(environment)
        if self._started:
            raise _Unmeasured("direct supply seat already started")
        self._started = True
        try:
            view = await _view(seat, self._role)
            prompt = _prompt(instruction, self._role, view, self._rule)
            metadata.update(
                view_sha256=sha256(_json(view).encode()).hexdigest(),
                prompt_sha256=sha256(prompt.encode()).hexdigest(),
                phase="model_pending",
            )
            text = await _ask(prompt, self._ticket, self._role, context, metadata)
            metadata["phase"] = "validating_reply"
            action = _action(text, self._role)
            metadata["phase"] = "submission_pending"
            receipt = await _request(seat, _ACTIONS[self._role], action)
            if receipt.keys() != {"ok"} or receipt["ok"] is not True:
                raise _Unmeasured("supply submission rejected")
            metadata.update(phase="submitted", action=action)
        except _Unmeasured:
            raise
        except (RuntimeError, OSError, ValueError, RecursionError):
            raise _Unmeasured("direct supply seat failed") from None


class SupplySender(_SupplySeat):
    _role = "orders"

    @staticmethod
    @override
    def name() -> str:
        return "seatlab-supply-sender"


class CurrentFirstSender(SupplySender):
    _rule = RULE

    @staticmethod
    @override
    def name() -> str:
        return "seatlab-supply-current-first-sender"


class SupplyReceiver(_SupplySeat):
    _role = "routes"

    @staticmethod
    @override
    def name() -> str:
        return "seatlab-supply-receiver"
