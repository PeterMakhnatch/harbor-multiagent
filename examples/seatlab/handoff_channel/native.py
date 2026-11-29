import json
from functools import cache
from itertools import combinations, permutations, product
from pathlib import Path
from runpy import run_path
from typing import Any

from ...native_evidence import Record
from ..supply_partners import handoff_physics as physics
from ..supply_partners.tasklib import supply
from .limits import Case, Panel, Policy
from .panel import Study, packet


@cache
def _table() -> physics.StockTable:
    return physics.StockTable(json.loads(physics.TABLE.read_bytes()), physics.TABLE_PIN)


def _delivery(case: int, round_: Any, lane: int) -> int:
    round_.route(lane, 0)
    request = round_.request()
    native_stock = _table().batch([request])[0]
    return supply.score_request(case, list(request), native_stock)


def _supply_replay(cases: list[int], rule: Policy) -> tuple[int, ...]:
    rewards = []
    for case in cases:
        round_ = supply.Round(case)
        round_.send(str(rule.send[packet(round_.view("orders"))]))
        delivered = round_.view("routes")
        symbol = int(delivered["message"])
        own = dict(delivered, message=None)
        rewards.append(_delivery(case, round_, rule.choose(packet(own), symbol)))
    return tuple(rewards)


def supply_study(revised_only: bool) -> Study:
    world_ids: list[int] = []
    cases: list[Case] = []
    wire: dict[str, list[int]] = {
        "changed": [],
        "which_alternative": [],
        "current_material": [],
    }
    for i in range(supply.CASE_COUNT):
        round_ = supply.Round(i)
        sender, receiver = round_.view("orders"), round_.view("routes")
        initial, latest = sender["initial"], sender["latest"]
        if revised_only and initial == latest:
            continue
        alternatives = sorted(m for m in supply.ITEMS if m != initial)
        wire["changed"].append(int(initial != latest))
        wire["which_alternative"].append(int(latest == alternatives[1]))
        wire["current_material"].append(supply.ITEMS.index(latest))
        outcomes = tuple(
            _delivery(i, supply.Round(i), lane) for lane in range(len(supply.ITEMS))
        )
        world_ids.append(i)
        cases.append(
            Case(f"supply-{i:02d}", packet(sender), packet(receiver), outcomes)
        )
    return Study(
        Panel(cases),
        ("lane_0", "lane_1", "lane_2"),
        wire,
        lambda rule: _supply_replay(world_ids, rule),
    )


_DISPATCH = Path(__file__).resolve().parents[2] / "tasks" / "dispatch-handoff"


@cache
def _dispatch_sources() -> tuple[Any, Any, tuple[str, ...]]:
    stock = run_path(str(_DISPATCH / "environment" / "seatworld.py"))
    verify = run_path(str(_DISPATCH / "tests" / "score.py"))
    return stock["World"], verify["score"], stock["BAYS"]


def _dispatch_world(seed: int) -> tuple[Any, Record, Record]:
    world_class, _, _ = _dispatch_sources()
    world = world_class(
        {
            "schema": "seatlab.scenario/v1",
            "seed": seed,
            "episodes": 1,
            "condition": "fresh",
        }
    )
    sender = world.view("inventory")
    world.submit("inventory", {"rows": sender["cases"]})
    receiver = world.view("dispatch")
    if receiver["cases"][0]["messages"] != [sender["cases"][0]["reports"][1]]:
        raise ValueError("native receiver did not receive the final inventory report")
    return world, sender, receiver


def _own(receiver: Record) -> bytes:
    return packet(dict(receiver, cases=[dict(receiver["cases"][0], messages=[])]))


def _native_bay(world: Any, bay: str) -> int:
    _, verifier, _ = _dispatch_sources()
    world.submit("dispatch", {"rows": [{"id": 0, "bay": bay}]})
    return verifier(world.evidence())["optimal"]


def _dispatch_replay(seeds: list[int], rule: Policy) -> tuple[int, ...]:
    _, _, bays = _dispatch_sources()
    rewards = []
    for seed in seeds:
        world, sender, receiver = _dispatch_world(seed)
        symbol = rule.send[packet(sender)]
        rewards.append(_native_bay(world, bays[rule.choose(_own(receiver), symbol)]))
    return tuple(rewards)


def dispatch_study() -> Study:
    _, _, bays = _dispatch_sources()
    pairs = list(combinations(bays, 2))
    expected = set(product(pairs, permutations(range(1, len(bays) + 1))))
    seeds: list[int] = []
    cases: list[Case] = []
    wire: dict[str, list[int]] = {"bay_A_available": [], "available_pair": []}
    for seed in range(8192):
        world, sender, receiver = _dispatch_world(seed)
        available = tuple(sender["cases"][0]["reports"][1]["available"])
        ranks = tuple(receiver["cases"][0]["utilities"][b] for b in bays)
        cell = available, ranks
        if cell not in expected:
            continue
        expected.remove(cell)
        wins = tuple(
            _native_bay(world if i == 0 else _dispatch_world(seed)[0], bay)
            for i, bay in enumerate(bays)
        )
        cases.append(Case(f"dispatch-{seed}", packet(sender), _own(receiver), wins))
        wire["bay_A_available"].append(int(bays[0] in available))
        wire["available_pair"].append(pairs.index(available))
        seeds.append(seed)
        if not expected:
            break
    if expected:
        raise ValueError(
            "native seed panel does not cover all availability and rank combinations"
        )
    return Study(Panel(cases), bays, wire, lambda rule: _dispatch_replay(seeds, rule))
