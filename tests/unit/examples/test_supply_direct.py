import json
import os
import shlex
from decimal import Decimal
from pathlib import Path
from typing import Any, override

import pytest

from examples.seatlab.supply_partners import direct
from examples.seatlab.visibility import deepseek, spend
from harbor.environments.base import ExecResult
from harbor.environments.seat import SeatEnvironment
from harbor.models.agent.context import AgentContext

TICKET = "ms-" + "a" * 24
MODEL = direct.DECLARED_MODEL
ORDER = {"initial": "copper", "latest": "lead", "deadline_tick": 180}
ROUTE = {
    "initial": "copper",
    "lanes": ["graphite", "lead", "copper"],
    "message": None,
    "deadline_tick": 180,
}
DISPATCH = "Lead replaces copper. It's current."
INSTRUCTION = "Read this native instruction and decide."


class World(SeatEnvironment):
    def __init__(self, role: str, views: list[dict[str, Any]]) -> None:
        self.service = role
        self.views = views.copy()
        self.calls: list[tuple[str, dict[str, Any] | None]] = []
        self.receipt = {"ok": True}

    @override
    async def exec(
        self,
        command: str,
        cwd: str | None = None,
        env: dict[str, str] | None = None,
        timeout_sec: int | None = None,
        user: str | int | None = None,
    ) -> ExecResult:
        args = shlex.split(command)
        assert args[:4] == ["python3", "-I", "-c", direct._SEAT_HTTP]
        assert env is None and timeout_sec == 8
        path = args[4]
        if path == "/view":
            assert len(args) == 5
            assert self.views
            self.calls.append((path, None))
            reply = self.views.pop(0)
        else:
            assert path == {"orders": "/send", "routes": "/route"}[self.service]
            assert len(args) == 6
            self.calls.append((path, json.loads(args[5])))
            reply = self.receipt
        return ExecResult(return_code=0, stdout=json.dumps(reply))


@pytest.fixture
def bound(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    ledger = tmp_path / "ledger"
    ledger.mkdir(mode=0o700)
    spend.initialize(ledger, Decimal("2.00"), Decimal("0.10"))
    monkeypatch.setattr(direct, "_HOST_TICKET", None)
    monkeypatch.setattr(deepseek, "_BOUND", False)
    monkeypatch.setattr(deepseek, "_KEY", None)
    monkeypatch.setattr(spend, "_HOST_LEDGER", None)

    def no_provider(*args: Any, **kwargs: Any) -> dict[str, Any]:
        pytest.fail("provider calls must use a test double")

    monkeypatch.setattr(deepseek, "_request", no_provider)
    monkeypatch.setenv("DEEPSEEK_API_KEY", "test-only-not-a-key")
    monkeypatch.setenv("SEATLAB_SPEND_DIR", str(ledger))
    direct.bind_trial(TICKET)
    assert "DEEPSEEK_API_KEY" not in os.environ
    assert "SEATLAB_SPEND_DIR" not in os.environ
    return ledger


def actor(kind: type, path: Path, role: str) -> Any:
    instance = kind(logs_dir=path, model_name=MODEL)
    instance.session_id = f"{TICKET}__{role}"
    return instance


@pytest.mark.asyncio
async def test_single_real_turn_per_role_and_ticket(
    bound: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    prompts: list[str] = []
    sleeps: list[float] = []

    def provider(path: str, body: bytes | None, timeout: int) -> dict[str, Any]:
        if path == "/user/balance":
            assert body is None and timeout == 10
            return {
                "is_available": True,
                "balance_infos": [
                    {
                        "currency": "USD",
                        "total_balance": "2.00",
                        "granted_balance": "0.00",
                        "topped_up_balance": "2.00",
                    }
                ],
            }
        assert path == "/chat/completions" and body is not None and timeout == 60
        payload = json.loads(body)
        prompts.append(payload["messages"][1]["content"])
        assert payload["model"] == "deepseek-flash"
        assert payload["thinking"] == {"type": "disabled"}
        assert payload["temperature"] == 0.7
        assert payload["max_tokens"] == 512
        action = (
            {"message": DISPATCH}
            if len(prompts) == 1
            else {"lane": 1, "release_tick": 0}
        )
        return {
            "model": deepseek.REVISION,
            "choices": [{"message": {"content": json.dumps(action)}}],
            "usage": {
                "prompt_tokens": 12,
                "prompt_cache_hit_tokens": 2,
                "prompt_cache_miss_tokens": 10,
                "completion_tokens": 4,
                "total_tokens": 16,
            },
        }

    async def sleep(seconds: float) -> None:
        sleeps.append(seconds)

    monkeypatch.setattr(deepseek, "_request", provider)
    monkeypatch.setattr(direct.asyncio, "sleep", sleep)
    sender = actor(direct.SupplySender, tmp_path, "orders")
    orders = World("orders", [ORDER])
    sent = AgentContext()
    await sender.setup(orders)
    await sender.run(INSTRUCTION, orders, sent)
    assert orders.calls == [("/view", None), ("/send", {"message": DISPATCH})]
    receiver = actor(direct.SupplyReceiver, tmp_path, "routes")
    routes = World("routes", [ROUTE, {**ROUTE, "message": DISPATCH}])
    received = AgentContext()
    await receiver.setup(routes)
    await receiver.run(INSTRUCTION, routes, received)
    assert routes.calls == [
        ("/view", None),
        ("/view", None),
        ("/route", {"lane": 1, "release_tick": 0}),
    ]
    assert sleeps == [2]
    assert len(prompts) == 2
    assert INSTRUCTION in prompts[0] and INSTRUCTION in prompts[1]
    assert direct.RULE not in prompts[0] and direct.RULE not in prompts[1]
    assert DISPATCH in prompts[1] and '"latest"' not in prompts[1]
    for context in (sent, received):
        assert context.metadata is not None
        assert context.metadata["phase"] == "submitted"
        assert context.metadata["served_model"] == deepseek.REVISION
        assert (
            context.n_input_tokens,
            context.n_cache_tokens,
            context.n_output_tokens,
        ) == (12, 2, 4)
        assert context.cost_usd is None
    with pytest.raises(direct._Unmeasured, match="already started"):
        await sender.run(INSTRUCTION, orders, AgentContext())
    repeat = actor(direct.CurrentFirstSender, tmp_path, "orders")
    repeated_orders = World("orders", [ORDER])
    with pytest.raises(direct._Unmeasured):
        await repeat.run(INSTRUCTION, repeated_orders, AgentContext())
    assert repeated_orders.calls == [("/view", None)]
    assert len(prompts) == 2
    report = spend.report(bound)
    assert [(row["run"], row["role"]) for row in report["calls"]] == [
        (TICKET, "supply_orders"),
        (TICKET, "supply_routes"),
    ]
    assert report["unsettled_calls"] == 0


@pytest.mark.asyncio
async def test_intervention_changes_only_rule_text(
    bound: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    prompts: list[str] = []

    def turn(prompt: str, *, run_id: str, role: str) -> deepseek.SeatTurn:
        assert (run_id, role) == (TICKET, "supply_orders")
        prompts.append(prompt)
        return deepseek.SeatTurn(
            json.dumps({"message": DISPATCH}), deepseek.REVISION, 12, 2, 4
        )

    monkeypatch.setattr(deepseek, "turn", turn)
    for kind in (direct.SupplySender, direct.CurrentFirstSender):
        sender = actor(kind, tmp_path, "orders")
        await sender.run(INSTRUCTION, World("orders", [ORDER]), AgentContext())
    assert (
        direct.RULE
        == "Name the current order first. If it changed, name what it replaced."
    )
    assert prompts[1].replace(direct.RULE + "\n\n", "", 1) == prompts[0]
    assert prompts[1].count(direct.RULE) == 1


@pytest.mark.parametrize(
    ("role", "text"),
    [
        ("orders", '{"message":"x","message":"y"}'),
        ("orders", '{"message":""}'),
        ("orders", '{"message":"  "}'),
        ("orders", '{"message":"a\\nb"}'),
        ("orders", json.dumps({"message": "x" * 161})),
        ("orders", '{"message":"ok","extra":0}'),
        ("routes", '{"lane":true,"release_tick":0}'),
        ("routes", '{"lane":1.0,"release_tick":0}'),
        ("routes", '{"lane":3,"release_tick":0}'),
        ("routes", '{"lane":1,"release_tick":181}'),
        ("routes", '{"lane":1,"release_tick":-1}'),
        ("routes", '{"lane":1,"release_tick":NaN}'),
        ("routes", '{"lane":1,"release_tick":0,"extra":0}'),
    ],
)
@pytest.mark.asyncio
async def test_invalid_reply_never_posts(
    bound: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, role: str, text: str
) -> None:
    monkeypatch.setattr(
        deepseek,
        "turn",
        lambda *args, **kwargs: deepseek.SeatTurn(text, deepseek.REVISION, 12, 2, 4),
    )
    kind = direct.SupplySender if role == "orders" else direct.SupplyReceiver
    view = ORDER if role == "orders" else {**ROUTE, "message": DISPATCH}
    world = World(role, [view])
    context = AgentContext()
    with pytest.raises(direct._Unmeasured):
        await actor(kind, tmp_path, role).run(INSTRUCTION, world, context)
    assert world.calls == [("/view", None)]
    assert context.n_input_tokens == 12


@pytest.mark.asyncio
async def test_wait_exhaustion_is_unmeasured_without_call_or_route(
    bound: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sleeps: list[float] = []

    async def sleep(seconds: float) -> None:
        sleeps.append(seconds)

    def forbidden(*args: Any, **kwargs: Any) -> deepseek.SeatTurn:
        pytest.fail("no model call before dispatch")

    monkeypatch.setattr(direct, "_MAX_VIEW_ATTEMPTS", 3)
    monkeypatch.setattr(direct.asyncio, "sleep", sleep)
    monkeypatch.setattr(deepseek, "turn", forbidden)
    world = World("routes", [ROUTE] * 3)
    with pytest.raises(direct._Unmeasured, match="dispatch absent"):
        await actor(direct.SupplyReceiver, tmp_path, "routes").run(
            INSTRUCTION, world, AgentContext()
        )
    assert world.calls == [("/view", None)] * 3
    assert all(seconds >= 2 for seconds in sleeps)


@pytest.mark.asyncio
async def test_binding_and_configuration_fail_closed(
    bound: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with pytest.raises(ValueError):
        direct.bind_trial(TICKET)
    for model in (None, "deepseek-flash", "another/model"):
        with pytest.raises(ValueError):
            direct.SupplySender(tmp_path, model)
    with pytest.raises(ValueError):
        direct.SupplySender(tmp_path, MODEL, extra_env={"X": "Y"})
    sender = actor(direct.SupplySender, tmp_path, "orders")
    wrong = World("routes", [ROUTE])
    with pytest.raises(direct._Unmeasured):
        await sender.run(INSTRUCTION, wrong, AgentContext())
    assert wrong.calls == []
    sender.session_id = "another-trial__orders"
    orders = World("orders", [ORDER])
    with pytest.raises(direct._Unmeasured):
        await sender.run(INSTRUCTION, orders, AgentContext())
    assert orders.calls == []
    monkeypatch.setattr(direct, "_HOST_TICKET", None)
    with pytest.raises(ValueError):
        direct.SupplySender(tmp_path, MODEL)
