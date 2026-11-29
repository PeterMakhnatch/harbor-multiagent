from . import handoff_tape
from .handoff_physics import StockTable
from .tasklib import supply


class Deadlines:
    def __init__(self, table: StockTable):
        self._latest: dict[tuple[int, int], int] = {}
        for layout in range(len(supply.LAYOUTS)):
            for lane in range(len(supply.ITEMS)):
                actions = [
                    (layout, lane, tick) for tick in range(supply.DEADLINE_TICK + 1)
                ]
                on_time = [
                    tick
                    for (_, _, tick), observation in zip(
                        actions, table.batch(actions), strict=True
                    )
                    if any(observation["at_deadline"])
                ]
                if not on_time:
                    raise ValueError(
                        f"no on-time tick for layout {layout}, lane {lane}"
                    )
                latest = on_time[-1]
                if on_time != list(range(latest + 1)):
                    raise ValueError(
                        f"non-contiguous on-time interval from zero for layout {layout}, lane {lane}"
                    )
                self._latest[layout, lane] = latest

    def project(self, lanes: list[str], lane: int, release_tick: int) -> dict:
        if (
            type(lanes) is not list
            or len(lanes) != len(supply.ITEMS)
            or any(type(item) is not str for item in lanes)
            or tuple(lanes) not in supply.LAYOUTS
        ):
            raise ValueError("lanes must be an exact public layout permutation")
        if type(lane) is not int or not 0 <= lane < len(supply.ITEMS):
            raise ValueError("invalid receiver lane")
        if (
            type(release_tick) is not int
            or not 0 <= release_tick <= supply.DEADLINE_TICK
        ):
            raise ValueError("invalid receiver release tick")
        layout = supply.LAYOUTS.index(tuple(lanes))
        latest = self._latest[layout, lane]
        projected = min(release_tick, latest)
        return {
            "lane": lane,
            "proposed_tick": release_tick,
            "release_tick": projected,
            "latest_safe_tick": latest,
            "changed": projected != release_tick,
        }


def apply(
    tape: dict, answers: list[dict], *, deadlines: Deadlines
) -> tuple[list[dict], list[dict]]:
    turns = {row["id"]: row for row in handoff_tape.verify_tape(tape)}
    if type(answers) is not list or len(answers) > len(turns):
        raise ValueError("invalid receiver answer list")
    seen = set()
    assisted = []
    changes = []
    for answer in answers:
        if type(answer) is not dict or answer.keys() != {"id", "lane", "release_tick"}:
            raise ValueError("invalid receiver answer fields")
        turn_id = answer["id"]
        if type(turn_id) is not str or turn_id not in turns or turn_id in seen:
            raise ValueError("unknown or duplicate receiver answer ID")
        turn = turns[turn_id]
        if turn["message"] is None:
            raise ValueError("receiver answer for unavailable sender")
        round_ = supply.Round(turn["case"])
        round_.route(answer["lane"], answer["release_tick"])
        projection = deadlines.project(
            round_.view("routes")["lanes"], answer["lane"], answer["release_tick"]
        )
        seen.add(turn_id)
        assisted.append({**answer, "release_tick": projection["release_tick"]})
        if projection["changed"]:
            changes.append({"id": turn_id, **projection})
    return assisted, changes
