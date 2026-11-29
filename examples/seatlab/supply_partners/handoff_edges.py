import argparse
import json
import sys
from pathlib import Path

from ... import native_study as native
from ...native_evidence import Record
from . import handoff_grade, handoff_physics, handoff_tape
from .handoff_cli import _record
from .tasklib import supply


def _breaks(table: handoff_physics.StockTable, layout: int, lane: int) -> list[int]:
    series = table.batch(
        [(layout, lane, tick) for tick in range(supply.DEADLINE_TICK + 1)]
    )
    return [tick for tick in range(1, len(series)) if series[tick - 1] != series[tick]]


def _actions(case: int, ticks: list[int]) -> list[tuple[int, int, int, int]]:
    world = supply.Round(case)
    layout = world.request()[0]
    order = world.view("orders")
    lanes = supply.LAYOUTS[layout]
    stale, current = lanes.index(order["initial"]), lanes.index(order["latest"])
    initial = supply.ITEMS.index(order["initial"])
    return [(stale, 0, current, supply.DEADLINE_TICK)] + [
        (current, tick - 1, current, tick)
        for index, tick in enumerate(ticks)
        if index % len(supply.ITEMS) == initial
    ]


def create() -> tuple[Record, Record, Record]:
    table = handoff_physics.StockTable(
        _record(handoff_physics.TABLE), handoff_physics.TABLE_PIN
    )
    changes = {
        (layout, lane): _breaks(table, layout, lane)
        for layout in range(len(supply.LAYOUTS))
        for lane in range(len(supply.ITEMS))
    }
    plan = handoff_tape.plan(list(range(supply.CASE_COUNT)), 3)
    messages, before, after = [], [], []
    covered = set()
    for case in plan["cases"]:
        world = supply.Round(case)
        view = world.view("orders")
        layout = world.request()[0]
        lane = supply.LAYOUTS[layout].index(view["latest"])
        cells = _actions(case, changes[layout, lane])
        names = [
            (wave, sender)
            for wave in range(plan["repeats"])
            for sender in handoff_tape.SENDERS
        ]
        native.require(
            len(cells) == len(names),
            "pinned physics no longer fits the registered design",
        )
        for index, ((wave, sender), (b_lane, b_tick, a_lane, a_tick)) in enumerate(
            zip(names, cells, strict=True)
        ):
            turn = f"c{case:02d}-w{wave}-{sender}"
            message = (
                f"Current order: {view['latest']}."
                if sender == "ordinary"
                else f"Current order: {view['latest']}. Previous order: {view['initial']}."
            )
            messages.append({"id": turn, "message": message})
            before.append({"id": turn, "lane": b_lane, "release_tick": b_tick})
            after.append({"id": turn, "lane": a_lane, "release_tick": a_tick})
            if index:
                covered.add((layout, lane, a_tick))
    native.require(
        covered
        == {
            (layout, lane, tick)
            for (layout, lane), ticks in changes.items()
            for tick in ticks
        },
        "inventory transition coverage is incomplete",
    )
    tape = handoff_tape.freeze(plan, messages)
    packet = handoff_grade.grade(tape, before, after, run_batch=table.batch)
    summary = {
        "schema": "seatlab.supply-edge-matrix/v1",
        "source": "scripted_world_qualification",
        "cases": len(plan["cases"]),
        "layout_lane_pairs": len(changes),
        "two_sided_stock_transitions": len(covered),
        "endpoint_pairs": len(plan["cases"]),
        "registered_native_trials": len(before) + len(after),
        "distinct_physical_requests": len(packet["rows"]),
        "tape_pin": handoff_tape.pin(tape),
        "grade_pin": handoff_tape.pin(packet),
        "stock_table_pin": handoff_physics.TABLE_PIN,
    }
    return tape, packet, summary


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Prepare native cases on both sides of every inventory change. Starts no models or containers."
    )
    parser.add_argument(
        "--out", type=Path, required=True, help="new directory for the tape and grade"
    )
    args = parser.parse_args()
    try:
        tape, packet, report = create()
        args.out.mkdir(mode=0o700, exist_ok=False)
        for name, data in (("tape", tape), ("grade", packet), ("matrix", report)):
            native.write_exclusive(args.out / (name + ".json"), data, 0o444)
    except (OSError, ValueError) as error:
        print(f"breakpoint matrix: {error}", file=sys.stderr)
        return 2
    print(json.dumps(report, allow_nan=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
