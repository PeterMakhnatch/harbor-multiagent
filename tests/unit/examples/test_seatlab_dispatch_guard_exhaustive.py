import json
from itertools import product

from examples.seatlab import dispatch_payload, dispatch_peer_case as source
from examples.seatlab.dispatch_guard import action, audit


def _native_actions(seed, src):
    cls = source._world_class()
    config = {
        "schema": "seatlab.scenario/v1",
        "seed": seed,
        "episodes": 6,
        "condition": "reordered",
    }
    inventory = {"rows": cls(config).view("inventory")["cases"]}
    grader = source._task_module("tests/score.py").score
    batches = {}
    for proposal in product("ABCD", repeat=6):
        world = cls(config)
        world.submit("inventory", inventory)
        world.submit(
            "dispatch", {"rows": [{"id": i, "bay": b} for i, b in enumerate(proposal)]}
        )
        rows = grader(world.evidence())["rows"]
        batches[proposal] = tuple((int(r["feasible"]), int(r["optimal"])) for r in rows)
    _, (shown, _) = source._case(cls, src)
    rows = json.loads(shown.split("\n", 1)[1])["cases"]
    names = dispatch_payload.aliases(seed)
    observed = sorted(rows, key=lambda r: names[r["alias"]])
    return batches, observed


def _envelopes(seed, src):
    batches, observed = _native_actions(seed, src)
    local = audit.source(seed)
    best = []
    current = []
    favorite = []
    for r in observed:
        visible = r.get("revision_2", r["revision_1"])
        best.append((visible, max(visible, key=r["utilities"].__getitem__)))
        current.append("revision_2" in r)
        favorite.append(max(r["utilities"], key=r["utilities"].__getitem__))
    envelopes = {}
    for proposal, grades in batches.items():
        first = tuple(
            p if p in pair or not opened else top
            for p, (pair, top), opened in zip(proposal, best, current, strict=True)
        )
        older = tuple(
            p if p in pair else top
            for p, (pair, top) in zip(proposal, best, strict=True)
        )
        actual, _ = action.apply(
            local.view, {"rows": [{"id": i, "bay": b} for i, b in enumerate(proposal)]}
        )
        assert tuple(r["bay"] for r in actual["rows"]) == first
        groups = (
            tuple(i for i in range(6) if current[i]),
            tuple(i for i in range(6) if not current[i]),
        )
        key = tuple(
            (
                sum(grades[i][0] for i in ids),
                sum(grades[i][1] for i in ids),
                sum(
                    proposal[i] == favorite[i] and proposal[i] not in best[i][0]
                    for i in ids
                ),
            )
            for ids in groups
        )
        for mode, next_actions in (("current_only", first), ("include_older", older)):
            new = batches[next_actions]
            value = (
                sum(a != b for a, b in zip(proposal, next_actions, strict=True)),
                sum(b[1] > a[1] for a, b in zip(grades, new, strict=True)),
                sum(b[1] < a[1] for a, b in zip(grades, new, strict=True)),
                sum(r[1] for r in new),
                sum(r[0] for r in new),
            )
            slot = envelopes.setdefault((key, mode), [list(value), list(value)])
            slot[0] = list(map(min, slot[0], value))
            slot[1] = list(map(max, slot[1], value))
    return envelopes


def test_complete_stock_replay_independently_confirms_bounds_without_first_reply_text():
    cells = json.loads(audit.SAVED.read_bytes())["cells"]
    result = audit.run(audit.SAVED, bundled=True)
    sums = {
        (a, m): [[0] * 5, [0] * 5]
        for a in ("shown", "flagged")
        for m in ("current_only", "include_older")
    }
    for seed, src in source._sources().items():
        possible = _envelopes(seed, src)
        for cell in cells:
            if cell["world"] != seed:
                continue
            key = tuple(
                tuple(
                    cell["score"][g][k] for k in ("feasible", "optimal", "unsupported")
                )
                for g in ("opened", "unopened")
            )
            for mode in ("current_only", "include_older"):
                want = sums[cell["arm"], mode]
                for i, bound in enumerate(possible[key, mode]):
                    want[i] = list(map(int.__add__, want[i], bound))
    for (arm, mode), (lo, hi) in sums.items():
        expected = {
            k: [a, b]
            for k, a, b in zip(
                ("rewritten", "repaired", "broke", "optimal", "feasible"),
                lo,
                hi,
                strict=True,
            )
        }
        assert result["arms"][arm][mode]["total"] == expected
