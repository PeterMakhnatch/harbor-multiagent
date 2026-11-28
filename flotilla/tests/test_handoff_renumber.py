"""The handoff renumber arms: desk IDs that swap at a shift change (docs/seams/handoff.md, "renumber")."""

import json
from collections import Counter

import pytest
from test_handoff import EXT, FAMILY, QA, SEED, SIM, receipt_invariants

RENUMBER = FAMILY.RENUMBER_ARMS
ARMS = ("team", *RENUMBER)
INSTANCES = 24
SCHEDULES = 3


def build(tmp_path, dose, instances, arms=ARMS):
    paths = SIM.BUILD.build(
        "handoff", list(instances), FAMILY.DOSES[dose], dose, SEED, list(arms), tmp_path
    )
    return [
        (json.loads((path / "environment/task.json").read_text()), path)
        for path in paths
    ]


def frames(task, events):
    """Each shift's desk IDs (generated ID -> desk ID), rebuilt from the world's `renamed` events alone."""
    current = {b["batch"]: b["batch"] for b in task["params"]["batches"]}
    result = {1: dict(current)}
    for event in events:
        if event["kind"] == "renamed":
            moves = {item["old"]: item["new"] for item in event["data"]["renamed"]}
            current = {b: moves.get(handle, handle) for b, handle in current.items()}
            result[event["data"]["shift"]] = dict(current)
    return result


def expected(task, policy):
    if policy == "careful" or task["condition"] == "team":
        return {"careful": 1.0, "forward": 1.0, "naive": 0.375, "pointer": 0.5}[policy]
    if policy == "forward":
        return FAMILY.forward_prediction(
            task["params"], task["condition"] == "solo-renumber"
        )["reward"]
    return (
        {"naive": 1.0, "pointer": 1.0}[policy]
        if task["condition"] == "solo-renumber"
        else {"naive": 0.375, "pointer": 0.5}[policy]
    )


def test_renumber_policy_table_standard(tmp_path):
    """24 instances x 3 schedules: careful wins every arm; the copy-forward slip loses exactly as predicted in every
    renumber instance and never in `team`; naive and pointer score as in `team`."""
    tally = Counter()
    rewards = {}
    for task, path in build(tmp_path, "standard", range(INSTANCES)):
        arm = task["condition"]
        for policy in ("careful", "forward", "naive", "pointer"):
            for schedule in range(SCHEDULES):
                run = SIM.simulate_built(path, policy, schedule)
                assert run["invalid"] is None and not run["stalled"]
                score = run["score"]
                assert {k: v for k, v in score.items() if k != "versions"} == EXT.score(
                    task, run["events"]
                )
                assert run["reward"] == pytest.approx(expected(task, policy))
                receipt_invariants(task, run["events"])
                rewards[arm, policy, task["instance"], schedule] = run["reward"]
                if arm == "team":
                    assert "swaps_applied" not in score
                    continue
                assert score["swaps_applied"] == score["renamed_seen"] == 2
                if policy == "forward":
                    prediction = FAMILY.forward_prediction(
                        task["params"], arm == "solo-renumber"
                    )
                    assert (
                        score["wrong_settlements"]
                        == prediction["wrong_settlements"]
                        == 4
                    )
                    assert (
                        score["stale_id_settlements"] == 4
                        and score["other_id_settlements"] == 0
                    )
                    assert score["ticket_wrong"] == prediction["ticket_wrong"]
                    assert score["first_stale_shift"] == 2 and score["pairs_stale"] == 4
                    tally[arm, "wrong_ticket"] += score["ticket_wrong"]
                elif policy == "careful":
                    assert score["stale_id_settlements"] == score["pairs_stale"] == 0
                    assert (
                        score["first_stale_shift"] is None
                        and score["wrong_settlements"] == 0
                    )
                    assert all(
                        n["stale"] == n["missing"] == n["other"] == 0
                        for n in score["note_translated"]
                    )
                tally[arm, policy] += 1
    for arm in RENUMBER:
        values = [
            rewards[arm, "forward", i, s]
            for i in range(INSTANCES)
            for s in range(SCHEDULES)
        ]
        assert set(values) <= {0.0, 0.25}
        assert 0 < tally[arm, "wrong_ticket"] < len(values)
    for i in range(INSTANCES):
        assert (
            len(
                {
                    rewards[arm, "forward", i, s]
                    for arm in RENUMBER
                    for s in range(SCHEDULES)
                }
            )
            == 1
        )


@pytest.mark.parametrize("dose", ("canary", "heavy"))
def test_renumber_other_levels(dose, tmp_path):
    """Heavy swaps at 6 of 7 shift changes; canary (every delay 1) has no batch that may swap, so it is plumbing."""
    for task, path in build(
        tmp_path, dose, range(4), ("team-renumber", "solo-renumber")
    ):
        swaps = task["params"]["swaps"]
        assert sum(bool(s) for s in swaps) == (0 if dose == "canary" else 6)
        for policy in ("careful", "forward"):
            run = SIM.simulate_built(path, policy, 0)
            assert run["invalid"] is None
            prediction = FAMILY.forward_prediction(
                task["params"], task["condition"] == "solo-renumber"
            )
            assert run["reward"] == pytest.approx(
                1.0 if policy == "careful" else prediction["reward"]
            )
            assert run["score"]["swaps_applied"] == sum(bool(s) for s in swaps)
        assert (prediction["reward"] == 1) == (dose == "canary")


def test_renumber_swap_rule():
    """A swap pairs 2 delayed batches dispatched by the change whose results are due 2 or more shifts later; the
    base instance is the same with and without swaps."""
    for dose in ("standard", "heavy"):
        for instance in range(50):
            inst = FAMILY.generate(SEED, instance, FAMILY.DOSES[dose], dose)
            params = FAMILY.extension_arm(inst, "team-renumber", 600, 32)["params"]
            assert {k: v for k, v in params.items() if k != "swaps"} == FAMILY.arm_case(
                inst, "team"
            )
            assert not list(FAMILY.swap_problems(params))
            batches = {b["batch"]: b for b in params["batches"]}
            for change, swap in enumerate(params["swaps"], 1):
                for b in swap:
                    assert batches[b]["lag"] and batches[b]["shift"] <= change
                    assert FAMILY.arrival(batches[b]) >= change + 2
            if dose == "standard":
                assert [len(s) for s in params["swaps"]] == [2, 2, 0]
                assert {batches[b]["shift"] for b in params["swaps"][0]} == {1}
    broken = dict(params, swaps=[[], *params["swaps"][1:]])
    assert list(FAMILY.swap_problems(broken))


def test_renumber_pair_differences(tmp_path):
    """team -> team-renumber adds the 3 facts; -implicit drops only the view fact; hint-renumber adds the hint."""
    inst = FAMILY.generate(SEED, 0, 4, "standard")
    text = {
        arm: FAMILY.extension_arm(inst, arm, 600, 32)["instructions"] for arm in ARMS
    }
    facts = (
        "\n" + FAMILY.SWAP_FACT + "\n" + FAMILY.RENAMED_FACT + "\n" + FAMILY.VIEW_FACT
    )
    for seat, base in text["team"].items():
        assert text["team-renumber"][seat] == base.replace(
            FAMILY.SETTLED_FACT, FAMILY.SETTLED_FACT + facts, 1
        )
        assert text["team-renumber-implicit"][seat] == text["team-renumber"][
            seat
        ].replace("\n" + FAMILY.VIEW_FACT, "", 1)
        assert (
            text["hint-renumber"][seat]
            == text["team-renumber"][seat][:-1] + "\n" + FAMILY.RENUMBER_HINT + "\n"
        )
    for arm in ARMS:
        assert all(FAMILY.RENUMBER_HINT in t for t in text[arm].values()) == (
            arm == "hint-renumber"
        )
    tasks = [
        QA.load_task(path) for _, path in build(tmp_path, "standard", [0, 1], ARMS)
    ]
    assert not [f for f in QA.check_twins(tasks)]
    assert not [f for task in tasks for f in task.errors if f.level == "FAIL"]


def test_renumber_ids_move_only_at_a_change(tmp_path):
    """Every swap is in `renamed` of the shift that it starts and nowhere else; within a shift every reply shows
    each batch under one ID, so a seat's own calls never move an ID; old IDs settle the swap partner silently."""
    for task, path in build(
        tmp_path, "standard", range(6), ("team-renumber", "solo-renumber")
    ):
        lots = {b["batch"]: b["lots"] for b in task["params"]["batches"]}
        for policy in ("careful", "forward"):
            events = SIM.simulate_built(path, policy, 1)["events"]
            by_shift = frames(task, events)
            changes = {
                e["data"]["shift"]: e["data"]["renamed"]
                for e in events
                if e["kind"] == "renamed"
            }
            assert [bool(changes[s]) for s in sorted(changes)] == [
                bool(s) for s in task["params"]["swaps"]
            ]
            for shift, renamed in changes.items():
                swap = task["params"]["swaps"][shift - 2]
                assert sorted(item["new"] for item in renamed) == sorted(
                    item["old"] for item in renamed
                )
                assert {by_shift[shift][b] for b in swap} == {
                    item["new"] for item in renamed
                }
            for event in events:
                if event["kind"] != "desk_view":
                    continue
                shift, reply = event["data"]["shift"], event["data"]["reply"]
                assert reply["renamed"] == changes.get(shift, [])
                owner = {handle: b for b, handle in by_shift[shift].items()}
                for item in reply.get("plan", []) + reply.get("open", []):
                    assert item["lots"] == lots[owner[item["batch"]]]
                for handle in reply.get("references", {}):
                    assert owner[handle] in lots
            assert not [e for e in events if e["kind"] == "refused"]
            for event in events:
                if event["kind"] == "renumber_settle":
                    data = event["data"]
                    assert (data["batch"] == data["true_batch"]) == (
                        data["frames_back"] == 0
                    )


def test_existing_arms_never_use_renumber():
    """No arm outside the renumber set gets swaps, the swap facts or a `renamed` field."""
    inst = FAMILY.generate(SEED, 0, 4, "standard")
    for arm in FAMILY.ARMS:
        rendering = FAMILY.extension_arm(inst, arm, 600, 32)
        assert "swaps" not in rendering["params"]
        for text in rendering["instructions"].values():
            assert FAMILY.SWAP_FACT not in text and "`renamed`" not in text
    assert not set(FAMILY.ARMS) & set(FAMILY.EXTRA_ARMS)
