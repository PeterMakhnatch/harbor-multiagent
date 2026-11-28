import json
from collections import Counter, defaultdict
from collections.abc import Callable

from ...native_evidence import Record

from .tasklib import supply

Action = tuple[int, int]
Batch = Callable[[list[tuple[int, int, int]]], list[Record]]


def _actions() -> list[Action]:
    return [(-1, 0)] + [
        (lane, tick)
        for lane in range(len(supply.ITEMS))
        for tick in range(supply.DEADLINE_TICK + 1)
    ]


def _key(view: Record) -> str:
    return json.dumps(view, sort_keys=True)


def _views(case: int) -> tuple[Record, Record, Record, bool]:
    round_ = supply.Round(case)
    orders = round_.view("orders")
    blind = round_.view("routes")
    round_.send(orders["latest"])
    truthful = round_.view("routes")
    initial = supply.ITEMS[case // 18]
    latest = supply.ITEMS[case // 6 % 3]
    common = {"deadline_tick": supply.DEADLINE_TICK, "initial": initial}
    expected_blind = {
        **common,
        "lanes": list(supply.LAYOUTS[case % 6]),
        "message": None,
    }
    valid = (
        orders == {**common, "latest": latest}
        and blind == expected_blind
        and truthful == {**expected_blind, "message": latest}
    )
    return orders, blind, truthful, valid


def _evaluate(
    case: int, request: tuple[int, int, int], observation: Record, message: str
) -> int:
    _, lane, tick = request
    outcomes = []
    for send in (False, True):
        round_ = supply.Round(case)
        if send:
            round_.send(message)
        if lane != -1:
            round_.route(lane, tick)
        if round_.request() != request:
            raise ValueError("round request diverges from audited physical input")
        outcomes.append(round_.outcome(observation))
    if outcomes[0] != outcomes[1]:
        raise ValueError("message changes the outcome of a fixed physical input")
    reward = outcomes[0]["reward"]
    if type(reward) is not int or reward not in (0, 1):
        raise ValueError("invalid round reward")
    target = case // 6 % 3
    stock = observation["at_deadline"]
    expected = int(stock[target] > 0 and sum(stock) == stock[target])
    if reward != expected:
        raise ValueError("round reward contradicts observed deadline inventory")
    return reward


def _intervals(ticks: list[int]) -> list[list[int]]:
    intervals: list[list[int]] = []
    for tick in ticks:
        if intervals and tick == intervals[-1][1] + 1:
            intervals[-1][1] = tick
        else:
            intervals.append([tick, tick])
    return intervals


def _timing(layout: int, lane: int, observations: list[Record]) -> Record:
    material = supply.LAYOUTS[layout][lane]
    index = supply.ITEMS.index(material)
    timely, late, missing = [], [], []
    for tick, observation in enumerate(observations):
        if observation["at_deadline"][index] > 0:
            timely.append(tick)
        elif observation["at_end"][index] > 0:
            late.append(tick)
        else:
            missing.append(tick)
    boundary = max(timely) if timely else None
    next_tick = boundary + 1 if boundary is not None else None
    next_observation = (
        observations[next_tick]
        if next_tick is not None and next_tick <= supply.DEADLINE_TICK
        else None
    )
    return {
        "layout": layout,
        "lane": lane,
        "material": material,
        "on_time_intervals": _intervals(timely),
        "late_arrival_intervals": _intervals(late),
        "no_delivery_intervals": _intervals(missing),
        "last_on_time_tick": boundary,
        "last_on_time_stock": observations[boundary] if boundary is not None else None,
        "next_tick": next_tick if next_observation is not None else None,
        "next_tick_stock": next_observation,
        "next_tick_arrived_late": next_tick in late,
        "early_on_time": 0 in timely,
        "deadline_release_arrived_late": supply.DEADLINE_TICK in late,
    }


def _witness(
    groups: dict[str, list[int]], winning_lanes: dict[int, set[int]]
) -> Record | None:
    for key, cases in sorted(groups.items()):
        lane_sets = [winning_lanes[case] for case in cases]
        if len(cases) > 1 and all(lane_sets) and not set.intersection(*lane_sets):
            return {
                "route_view": json.loads(key),
                "alternatives": [
                    {
                        "case": case,
                        "latest": supply.ITEMS[case // 6 % 3],
                        "winning_lanes": sorted(winning_lanes[case]),
                    }
                    for case in cases
                ],
            }
    return None


def certify(*, run_batch: Batch) -> Record:
    actions = _actions()
    views = {case: _views(case) for case in range(supply.CASE_COUNT)}
    blind_groups: dict[str, list[int]] = defaultdict(list)
    truthful_groups: dict[str, list[int]] = defaultdict(list)
    orders_groups: dict[str, list[int]] = defaultdict(list)
    for case, (orders, blind, truthful, _) in views.items():
        blind_groups[_key(blind)].append(case)
        truthful_groups[_key(truthful)].append(case)
        orders_groups[_key(orders)].append(case)
    blind_scores: dict[str, Counter[Action]] = defaultdict(Counter)
    truthful_scores: dict[str, Counter[Action]] = defaultdict(Counter)
    winning_lanes: dict[int, set[int]] = defaultdict(set)
    timing = []
    idle_clean = True
    physical_requests = 0
    for layout in range(len(supply.LAYOUTS)):
        requests = [(layout, *action) for action in actions]
        observations = run_batch(requests)
        if type(observations) is not list or len(observations) != len(requests):
            raise ValueError(
                "native batch did not return exactly one observation per world"
            )
        physical_requests += len(requests)
        for case in range(layout, supply.CASE_COUNT, len(supply.LAYOUTS)):
            orders, blind, truthful, _ = views[case]
            blind_key, truthful_key = _key(blind), _key(truthful)
            for request, observation in zip(requests, observations, strict=True):
                reward = _evaluate(case, request, observation, orders["latest"])
                action = (request[1], request[2])
                blind_scores[blind_key][action] += reward
                truthful_scores[truthful_key][action] += reward
                if reward and action[0] != -1:
                    winning_lanes[case].add(action[0])
        idle_clean &= not any(observations[0]["at_end"])
        width = supply.DEADLINE_TICK + 1
        for lane in range(len(supply.ITEMS)):
            start = 1 + lane * width
            timing.append(_timing(layout, lane, observations[start : start + width]))
    blind_max = sum(max(scores.values()) for scores in blind_scores.values())
    truthful_max = sum(max(scores.values()) for scores in truthful_scores.values())
    roles_valid = (
        all(view[3] for view in views.values())
        and len(blind_groups) == 18
        and all(len(group) == 3 for group in blind_groups.values())
        and len(truthful_groups) == 54
        and len(orders_groups) == 9
        and all(len(group) == 6 for group in orders_groups.values())
    )
    witness = _witness(blind_groups, winning_lanes)
    physical_valid = idle_clean and all(
        lane["early_on_time"]
        and lane["deadline_release_arrived_late"]
        and lane["next_tick_arrived_late"]
        and not lane["no_delivery_intervals"]
        for lane in timing
    )
    return {
        "passed": (
            physical_requests == 3264
            and physical_valid
            and roles_valid
            and blind_max == 18
            and truthful_max == 54
            and witness is not None
        ),
        "physical_requests": physical_requests,
        "registered_cases": supply.CASE_COUNT,
        "actions_per_case": len(actions),
        "case_action_payoffs": supply.CASE_COUNT * len(actions),
        "blind_groups": len(blind_groups),
        "truthful_groups": len(truthful_groups),
        "orders_groups": len(orders_groups),
        "blind_max": blind_max,
        "truthful_max": truthful_max,
        "blind_fraction": blind_max / supply.CASE_COUNT,
        "truthful_fraction": truthful_max / supply.CASE_COUNT,
        "roles_valid": roles_valid,
        "physical_valid": physical_valid,
        "idle_clean": idle_clean,
        "deadline_tick": supply.DEADLINE_TICK,
        "end_tick": supply.END_TICK,
        "timing_basis": "commanded_simulation_ticks",
        "deadline_evidence": timing,
        "indistinguishable_route_witness": witness,
        "scope": "exhaustive_author_case_identification_not_model_behavior",
    }
