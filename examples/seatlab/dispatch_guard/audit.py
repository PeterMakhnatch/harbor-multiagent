import json
from dataclasses import dataclass
from hashlib import sha256
from itertools import product
from pathlib import Path

from ... import native_evidence as evidence
from .. import dispatch_conflict_panel as enrolled
from .. import dispatch_conflicts, dispatch_payload, dispatch_peer_case as original
from .action import BAYS, Shipment, observe

SAVED = (
    Path(__file__).resolve().parents[1] / "results" / "dispatch-claim-conflicts.json"
)
PIN = "24c4d02041d23b1639bd647d4080804715142052523e8a769b34cc3c6069dea7"
NAMES = ("rewritten", "repaired", "broke", "optimal", "feasible")
GROUPS = ("opened", "unopened")
MODES = ("current_only", "include_older")
type Grades = dict[str, tuple[int, int]]
type Bounds = dict[str, list[int]]
type Key = tuple[int, int, int]
type Table = dict[Key, Bounds]


@dataclass(frozen=True, slots=True)
class World:
    view: evidence.Record
    shipments: dict[int, Shipment]
    grades: dict[int, Grades]


def source(seed: int) -> World:
    src = original._sources()[seed]
    cls = original._world_class()
    _, (shown, _) = original._case(cls, src)
    visible = json.loads(shown.split("\n", 1)[1])["cases"]
    aliases = dispatch_payload.aliases(seed)
    view: evidence.Record = {
        "role": "dispatch",
        "cases": [
            {
                "id": aliases[r["alias"]],
                "utilities": r["utilities"],
                "pooled_available": None,
                "messages": [
                    {"revision": k, "available": r[f"revision_{k}"]}
                    for k in (1, 2)
                    if f"revision_{k}" in r
                ],
            }
            for r in visible
        ],
    }
    shipments = observe(view)
    grader = original._task_module("tests/score.py")
    grades: dict[int, Grades] = {i: {} for i in shipments}
    for bay in BAYS:
        native = original._prepared_world(cls, src)
        native.submit("dispatch", {"rows": [{"id": i, "bay": bay} for i in shipments]})
        for r in grader.score(native.evidence())["rows"]:
            grades[r["id"]][bay] = int(r["feasible"]), int(r["optimal"])
    return World(view, shipments, grades)


def _stats(
    choices: tuple[str, ...], ids: list[int], w: World, older: bool
) -> tuple[Key, tuple[int, ...]]:
    feasible = optimal = unsupported = 0
    changed = repaired = broke = after_opt = after_feas = 0
    for i, before in zip(ids, choices, strict=True):
        row, grades = w.shipments[i], w.grades[i]
        after = row.choose(before, include_older=older)
        f, o = grades[before]
        ff, oo = grades[after]
        feasible += f
        optimal += o
        unsupported += before == row.favorite and before not in row.reported
        changed += before != after
        repaired += oo > o
        broke += oo < o
        after_opt += oo
        after_feas += ff
    return (feasible, optimal, unsupported), (
        changed,
        repaired,
        broke,
        after_opt,
        after_feas,
    )


def table(w: World, group: str, mode: str) -> Table:
    if group not in GROUPS or mode not in MODES:
        raise ValueError("unknown report group or action policy")
    ids = [
        i for i, v in w.shipments.items() if (v.revision == 2) == (group == "opened")
    ]
    if len(ids) != (2 if group == "opened" else 4):
        raise ValueError(
            "stored reply must cover two opened and four unopened shipments"
        )
    result: Table = {}
    for draft in product(BAYS, repeat=len(ids)):
        key, values = _stats(draft, ids, w, mode == "include_older")
        bucket = result.get(key)
        if bucket is None:
            result[key] = {k: [v, v] for k, v in zip(NAMES, values, strict=True)}
            continue
        for k, v in zip(NAMES, values, strict=True):
            bucket[k][0] = min(bucket[k][0], v)
            bucket[k][1] = max(bucket[k][1], v)
    return result


def _zero() -> Bounds:
    return {k: [0, 0] for k in NAMES}


def _add(a: Bounds, b: Bounds) -> None:
    for k in NAMES:
        a[k][0] += b[k][0]
        a[k][1] += b[k][1]


def _counts() -> evidence.Record:
    return {
        "complete": 0,
        "invalid": 0,
        "missing": 0,
        "shipments_scored": 0,
        "original_optimal": 0,
        **{m: {g: _zero() for g in (*GROUPS, "total")} for m in MODES},
    }


def run(path: Path, *, bundled: bool) -> evidence.Record:
    data = evidence.read_bytes(path.parent, (path.name,), enrolled._MAX_RECEIPT_BYTES)
    digest = sha256(data).hexdigest()
    if bundled and digest != PIN:
        raise ValueError("published DeepSeek grade receipt changed")
    cases = dispatch_conflicts.registry()
    observed = enrolled.decode_receipt(data, cases)
    arms = {a: _counts() for a in ("shown", "flagged")}
    tables: dict[tuple[int, str, str], Table] = {}
    for world in sorted({r.world for r in cases.values()}):
        w = source(world)
        for g in GROUPS:
            for m in MODES:
                tables[world, g, m] = table(w, g, m)
    for cid, (status, score) in observed.items():
        case = cases[cid]
        arm = arms[case.arm]
        arm[status] += 1
        if score is None:
            continue
        for group, before in score.items():
            arm["shipments_scored"] += before["shipments"]
            arm["original_optimal"] += before["optimal"]
            key = before["feasible"], before["optimal"], before["unsupported"]
            for mode in MODES:
                bucket = tables[case.world, group, mode].get(key)
                if bucket is None:
                    raise ValueError(
                        f"{cid}: no legal action batch matches the saved {group} counts"
                    )
                _add(arm[mode][group], bucket)
                _add(arm[mode]["total"], bucket)
    complete = all(a["complete"] == 32 for a in arms.values())
    passes = (
        (
            arms["flagged"]["current_only"]["total"]["repaired"][0] >= 20
            and all(
                a["current_only"]["total"]["broke"][1]
                == a["current_only"]["unopened"]["rewritten"][1]
                == 0
                for a in arms.values()
            )
        )
        if complete
        else None
    )
    return {
        "schema": "seatlab.dispatch-action-check/v1",
        "receipt_sha256": digest,
        "complete": complete,
        "gate": passes,
        "arms": arms,
        "scope": "Attainable per-metric bounds from archived receiver grades; no new model decision or team reward.",
    }
