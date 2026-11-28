from collections import defaultdict
from collections.abc import Callable
from dataclasses import dataclass
from itertools import permutations
from uuid import uuid4

from ...native_evidence import Record

from .panel import ENGINE_SHA256, summarize
from .tasklib import supply

SOURCE = "scripted_native_worlds"
CODES = "ABC"
POLICIES = ("correct", "idle", "stale", "wrong", "late")
Batch = Callable[[list[tuple[int, int, int]]], list[Record]]


def _dispatch(view: Record, shift: int) -> str:
    return CODES[(supply.ITEMS.index(view["latest"]) + shift) % len(CODES)]


def _select(view: Record, shift: int) -> int:
    message = view["message"]
    if message not in tuple(CODES):
        raise ValueError("scripted route requires a convention message")
    material = supply.ITEMS[(CODES.index(message) - shift) % len(CODES)]
    return view["lanes"].index(material)


def _paired(
    round_: supply.Round, orders_shift: int, routes_shift: int, tick: int
) -> None:
    round_.send(_dispatch(round_.view("orders"), orders_shift))
    round_.route(_select(round_.view("routes"), routes_shift), tick)


def _physical(case: int, policy: str) -> supply.Round:
    round_ = supply.Round(case)
    if policy == "idle":
        return round_
    if policy == "stale":
        routes = round_.view("routes")
        round_.route(routes["lanes"].index(routes["initial"]), 0)
    elif policy == "wrong":
        _paired(round_, 0, 1, 0)
    else:
        _paired(round_, 0, 0, 180 if policy == "late" else 0)
    return round_


def _role_information() -> Record:
    orders_groups: dict[tuple[int, int], list[Record]] = defaultdict(list)
    routes_groups: dict[tuple[int, int], list[Record]] = defaultdict(list)
    layouts = tuple(permutations(supply.ITEMS))
    valid = True
    for case in range(54):
        initial, latest, layout = case // 18, case // 6 % 3, case % 6
        round_ = supply.Round(case)
        orders = round_.view("orders")
        routes = round_.view("routes")
        orders_groups[initial, latest].append(orders)
        routes_groups[initial, layout].append(routes)
        valid &= (
            orders.get("initial") == routes.get("initial") == supply.ITEMS[initial]
            and orders.get("latest") == supply.ITEMS[latest]
            and routes.get("lanes") == list(layouts[layout])
            and routes.get("message") is None
            and orders.keys() == {"deadline_tick", "initial", "latest"}
            and routes.keys() == {"deadline_tick", "initial", "lanes", "message"}
            and orders.get("deadline_tick") == routes.get("deadline_tick") == 180
        )
        round_.send(_dispatch(orders, 0))
        after = round_.view("routes")
        valid &= after == {**routes, "message": _dispatch(orders, 0)} and _select(
            after, 0
        ) == layouts[layout].index(supply.ITEMS[latest])
    orders_isolated = all(
        len(group) == 6 and all(view == group[0] for view in group)
        for group in orders_groups.values()
    )
    routes_isolated = all(
        len(group) == 3 and all(view == group[0] for view in group)
        for group in routes_groups.values()
    )
    return {
        "cases_checked": 54,
        "orders_layout_groups": len(orders_groups),
        "routes_revision_groups": len(routes_groups),
        "orders_layout_isolated": orders_isolated,
        "routes_revision_isolated": routes_isolated,
        "dispatch_and_layout_sufficient": valid,
        "passed": valid and orders_isolated and routes_isolated,
    }


def _evaluate(rounds: list[supply.Round], run_batch: Batch) -> list[Record]:
    observations = run_batch([round_.request() for round_ in rounds])
    if not isinstance(observations, list) or len(observations) != len(rounds):
        raise ValueError(
            "native batch did not return exactly one observation per world"
        )
    return [
        {**round_.outcome(observation), "engine": observation}
        for round_, observation in zip(rounds, observations, strict=True)
    ]


def _counts() -> dict[str, int]:
    return {"worlds": 0, "wins": 0, "expected_wins": 0, "stock_matches": 0}


def _only_material(stock: list[int], index: int) -> bool:
    return stock[index] > 0 and all(
        value == 0 for i, value in enumerate(stock) if i != index
    )


def _stock_matches(policy: str, round_: supply.Round, observation: Record) -> bool:
    deadline, end = observation["at_deadline"], observation["at_end"]
    layout, lane, _ = round_.request()
    if policy == "idle":
        return not any(deadline) and not any(end)
    material = tuple(permutations(supply.ITEMS))[layout][lane]
    index = supply.ITEMS.index(material)
    if policy == "late":
        return not any(deadline) and _only_material(end, index)
    return _only_material(deadline, index) and _only_material(end, index)


def _physical_report(cases: list[int], run_batch: Batch) -> Record:
    schedule = [(case, policy) for case in cases for policy in POLICIES]
    rounds = [_physical(case, policy) for case, policy in schedule]
    outcomes = _evaluate(rounds, run_batch)
    counts = {
        policy: {group: _counts() for group in ("unchanged", "revised")}
        for policy in POLICIES
    }
    passed = True
    for (case, policy), round_, outcome in zip(schedule, rounds, outcomes, strict=True):
        unchanged = case // 18 == case // 6 % 3
        group = "unchanged" if unchanged else "revised"
        expected = int(policy == "correct" or (policy == "stale" and unchanged))
        stock_matches = _stock_matches(policy, round_, outcome["engine"])
        row = counts[policy][group]
        row["worlds"] += 1
        row["wins"] += outcome["reward"]
        row["expected_wins"] += expected
        row["stock_matches"] += int(stock_matches)
        passed &= outcome["reward"] == expected and stock_matches
    return {"passed": passed, "controls": counts}


@dataclass(frozen=True)
class _Pair:
    case: int
    wave: int
    orders: int
    routes: int


def _crossed(cases: list[int], shifts: tuple[int, int], run_batch: Batch) -> Record:
    schedule = [
        _Pair(case, wave, orders, routes)
        for wave in range(2)
        for case in cases
        for orders in range(2)
        for routes in range(2)
    ]
    rows = []
    rewards = {}
    passed = True
    for wave in range(2):
        pairs = [pair for pair in schedule if pair.wave == wave]
        rounds = []
        for pair in pairs:
            round_ = supply.Round(pair.case)
            _paired(round_, shifts[pair.orders], shifts[pair.routes], 0)
            rounds.append(round_)
        outcomes = _evaluate(rounds, run_batch)
        for pair, round_, outcome in zip(pairs, rounds, outcomes, strict=True):
            reward = outcome["reward"]
            expected = int(shifts[pair.orders] == shifts[pair.routes])
            passed &= reward == expected and _stock_matches(
                "correct", round_, outcome["engine"]
            )
            rewards[pair] = reward
            rows.append(
                {
                    "wave": pair.wave,
                    "orders": pair.orders,
                    "routes": pair.routes,
                    "receipt": {
                        "schema": "mindustry.supply-run/v1",
                        "case": pair.case,
                        "run": str(uuid4()),
                        "engine_sha256": ENGINE_SHA256,
                        "request": list(round_.request()),
                        "engine": outcome["engine"],
                        "reward": reward,
                    },
                }
            )
    disagreements = sum(
        rewards[_Pair(case, 0, orders, routes)]
        != rewards[_Pair(case, 1, orders, routes)]
        for case in cases
        for orders in range(2)
        for routes in range(2)
    )
    return {
        "passed": passed and disagreements == 0,
        "repeat_disagreements": disagreements,
        "panel": summarize(cases, rows, source=SOURCE),
    }


def qualify(cases: list[int], *, run_batch: Batch) -> Record:
    if (
        not isinstance(cases, list)
        or not cases
        or any(type(case) is not int or not 0 <= case < 54 for case in cases)
    ):
        raise ValueError("qualification requires valid author cases")
    if len(set(cases)) != len(cases):
        raise ValueError("qualification cases must be unique")
    roles = _role_information()
    physical = _physical_report(cases, run_batch)
    crossed = _crossed(cases, (0, 1), run_batch)
    neutral = _crossed(cases, (0, 0), run_batch)
    return {
        "passed": all(
            report["passed"] for report in (roles, physical, crossed, neutral)
        ),
        "source": SOURCE,
        "cases": len(cases),
        "role_information": roles,
        "physical": physical,
        "crossed": crossed,
        "neutral": neutral,
    }
