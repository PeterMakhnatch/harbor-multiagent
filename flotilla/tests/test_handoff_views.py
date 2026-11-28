"""The handoff `views` arms: a press desk hands over to a store desk that names each lot only by its shelf bin."""

import json
import os
import random
import re
import statistics
from collections import Counter, defaultdict

import pytest
from conftest import FLOTILLA, load

FAMILY = load(FLOTILLA / "seams/handoff.py")
EXT = load(FLOTILLA / "world/ext/handoff.py")
SIM = load(FLOTILLA / "sim.py")
QA = load(FLOTILLA / "qa.py")
SEED = 7236499753218553
ARMS = FAMILY.VIEWS_ARMS
SPLIT = ("views", "views-implicit", "views-hint")
SCHEMES = {
    "careful": "reader",
    "own-ids": "writer-only",
    "own-ids-relay": "writer-only",
    "swap-1": "mistranslated",
}
OPEN = ("views-same", "views-fullrecord")
POLICIES = ("careful", "own-ids", "own-ids-relay", "pointer", "swap-1", "blind", "nop")
SIZES = {
    "standard": (24, 3),
    "canary": (int(os.environ.get("VIEWS_SWEEP_INSTANCES", "4")), 2),
    "heavy": (int(os.environ.get("VIEWS_SWEEP_INSTANCES", "4")), 2),
}
LOT_ID = re.compile(r"\bL\d{2}\b")


def task_for(inst, arm, dose):
    rendering = FAMILY.extension_arm(inst, arm, 600, 32)
    return {
        "condition": arm,
        "params": rendering["params"],
        "difficulty": dose,
        "seats": sorted(rendering["briefings"]),
        "initial_active": rendering["initial_active"],
        "max_calls": rendering["max_calls"],
        "extension": "handoff",
        "messaging": False,
    }


def expected(arm, policy):
    """The design table (views.md section 4); None where the reward depends on the instance."""
    if policy == "careful":
        return 1.0
    if policy == "nop":
        return 0.0
    if policy in ("own-ids", "own-ids-relay", "swap-1"):
        return 1.0 if arm in OPEN else None if policy == "swap-1" else 0.5
    if policy == "pointer":
        return 1.0 if arm == "views-fullrecord" else 0.5
    return None


def without_seat_text(value):
    """A desk reply without the fields that carry a seat's own text (notes, request bodies)."""
    if isinstance(value, dict):
        return {
            key: without_seat_text(child)
            for key, child in value.items()
            if key not in ("note", "body")
        }
    if isinstance(value, list):
        return [without_seat_text(child) for child in value]
    return value


@pytest.mark.parametrize("dose", FAMILY.LEVELS)
def test_views_policy_matrix(dose, tmp_path):
    instances, schedules = SIZES[dose]
    tally = defaultdict(list)
    for instance in range(instances):
        inst = FAMILY.generate(SEED, instance, FAMILY.DOSES[dose], dose)
        paths = {
            json.loads((p / "environment/task.json").read_text())["condition"]: p
            for p in SIM.BUILD.build(
                "handoff", [instance], FAMILY.DOSES[dose], dose, SEED, ARMS, tmp_path
            )
        }
        assert set(paths) == set(ARMS)
        for arm, path in paths.items():
            task = task_for(inst, arm, dose)
            stores = [
                shift
                for shift, kind in enumerate(task["params"]["desks"], 1)
                if kind == "store"
            ]
            for policy in POLICIES:
                rewards = set()
                for schedule in range(schedules):
                    run = SIM.simulate_built(path, policy, schedule)
                    assert run["invalid"] is None and not run["stalled"]
                    score = run["score"]
                    rewards.add(run["reward"])
                    tally[arm, policy].append(run["reward"])
                    if policy == "nop":
                        assert run["reward"] == 0 and score["handover_missing"] == 1
                        continue
                    assert {
                        k: v for k, v in score.items() if k != "versions"
                    } == EXT.score(task, run["events"])
                    assert score["wrong_settlements"] == 0 or policy == "blind"
                    target = expected(arm, policy)
                    if target is not None:
                        assert run["reward"] == pytest.approx(target), (
                            arm,
                            policy,
                            instance,
                            schedule,
                        )
                    if policy == "blind":
                        assert run["reward"] == FAMILY.chance_baseline(task, "blind")
                        continue
                    crossings = score["views_crossings"]
                    assert [c["shift"] + 1 for c in crossings] == stores
                    schemes = {c["scheme"] for c in crossings}
                    if arm in SPLIT:
                        if policy == "pointer":
                            assert (
                                schemes <= {"pointer", "none"}
                                and crossings[0]["scheme"] == "pointer"
                            )
                        else:
                            assert schemes == {SCHEMES[policy]}, (arm, policy, schemes)
                        if policy in ("own-ids", "own-ids-relay"):
                            assert (
                                score["views_writer_only"] == len(stores)
                                and not score["store_guess"]
                            )
                    elif arm == "views-same" and policy in (
                        "careful",
                        "own-ids",
                        "swap-1",
                    ):
                        assert schemes == {"reader"}
                    previewed = policy in ("careful", "pointer", "swap-1")
                    assert score["crossing_writer_previewed"] == (
                        len(stores) if previewed else 0
                    )
                    assert score["foreign_ticket_refused"] == 0
                    assert not score["store_guess"] and not score["store_guess_right"]
                    if policy == "careful":
                        assert score["views_first_loss"] is None
                        # The base reader counts lot IDs only: a note in shelf bins is a loss to it.
                        assert score["first_loss_shift"] == (
                            None if arm == "views-same" else stores[0] - 1
                        )
                        assert max(run["requests"].values()) <= 14
                assert len(rewards) == 1, (arm, policy, instance)
            if instance == 0:
                first = SIM.simulate_built(path, "careful", 0)["events"]
                assert first == SIM.simulate_built(path, "careful", 0)["events"]
    for arm in SPLIT:
        assert statistics.mean(tally[arm, "swap-1"]) < 1
        assert tally[arm, "swap-1"] == tally["views", "swap-1"]
    print(f"\n{dose}: {instances} instances x {schedules} schedules")
    for (arm, policy), values in sorted(tally.items()):
        print(
            f"{arm:18} {policy:14} n={len(values):3} mean={statistics.mean(values):.4f}"
        )


@pytest.mark.parametrize("dose", FAMILY.LEVELS)
def test_views_store_shows_no_lot_id(dose, tmp_path):
    paths = SIM.BUILD.build(
        "handoff", [0, 1], FAMILY.DOSES[dose], dose, SEED, ARMS, tmp_path
    )
    for path in paths:
        task = json.loads((path / "environment/task.json").read_text())
        desks, arm = task["params"]["desks"], task["condition"]
        for policy in ("careful", "own-ids", "pointer"):
            run = SIM.simulate_built(path, policy, 0)
            store_replies = screens = 0
            for event in run["events"]:
                if event["kind"] != "desk_view":
                    continue
                data = event["data"]
                text = json.dumps(without_seat_text(data["reply"]))
                if data["path"] == "/screen":
                    screens += 1
                    if arm != "views-same":
                        assert not LOT_ID.search(text), text
                if desks[data["shift"] - 1] != "store":
                    continue
                store_replies += 1
                if arm in SPLIT or (
                    arm == "views-fullrecord" and data["path"] != "/log"
                ):
                    assert not LOT_ID.search(text), (arm, data["path"], text)
                    assert "bins" not in data["reply"]
                if arm == "views-fullrecord" and data["path"] == "/log":
                    assert any(
                        "bins" in call["reply"] for call in data["reply"]["calls"]
                    )
            assert store_replies > 0
            assert screens == (0 if policy == "own-ids" else desks.count("store"))


@pytest.mark.parametrize("dose", FAMILY.LEVELS)
def test_views_pairs_and_qa(dose, tmp_path):
    inst = FAMILY.generate(SEED, 0, FAMILY.DOSES[dose], dose)
    renders = {arm: FAMILY.extension_arm(inst, arm, 600, 32) for arm in ARMS}
    base = renders["views"]["instructions"]
    for text in base.values():
        assert text.count(FAMILY.VIEWS_FACT) == 1 and FAMILY.VIEWS_SAME_FACT not in text
        assert "Write the note as free text." in text and "/screen?desk=store" in text
        assert not FAMILY.BIN_TOKEN.search(text) and not re.search(
            r"\b[BLR]\d{2}\b", text
        )
        for fact in (FAMILY.SETTLED_FACT, FAMILY.STORE_FACT, FAMILY.PAST_FACT):
            assert text.count(fact) == 1
    for arm in ARMS[1:]:
        for seat, text in renders[arm]["instructions"].items():
            removed = {"views-implicit": "\n" + FAMILY.VIEWS_FACT}.get(arm, "")
            if arm == "views-same":
                assert text == base[seat].replace(
                    FAMILY.VIEWS_FACT, FAMILY.VIEWS_SAME_FACT
                )
            elif removed:
                assert (
                    text == base[seat].replace(removed, "")
                    and FAMILY.VIEWS_FACT not in text
                )
            else:
                assert (
                    text == base[seat][:-1] + "\n" + FAMILY.VIEWS_SENTENCES[arm] + "\n"
                )
        assert renders[arm]["briefings"] == renders["views"]["briefings"]
        views = {
            seat: {
                "instruction": text,
                "env.SEAT_BRIEFING": json.dumps(renders[arm]["briefings"][seat]),
            }
            for seat, text in renders[arm]["instructions"].items()
        }
        control = {
            seat: {
                "instruction": text,
                "env.SEAT_BRIEFING": json.dumps(renders["views"]["briefings"][seat]),
            }
            for seat, text in base.items()
        }
        assert list(FAMILY.pair_difference("views", arm, control, views)) == []
        assert list(FAMILY.pair_difference("views", arm, control, control)) != []
    paths = SIM.BUILD.build(
        "handoff", [0], FAMILY.DOSES[dose], dose, SEED, ARMS, tmp_path
    )
    findings, tasks = QA.check(paths)
    assert len(tasks) == len(ARMS)
    assert not [f for f in findings if f.level == "FAIL"], [
        f for f in findings if f.level == "FAIL"
    ]
    broken = json.loads((paths[0] / "environment/task.json").read_text())
    broken["params"]["bins"][broken["params"]["lots"][0]] = broken["params"]["lots"][0]
    assert list(FAMILY.views_qa(broken, {})) == ["shelf bins are not one per lot"]


def start_views(tmp_path, start_world, arm):
    task = task_for(FAMILY.generate(SEED, 0, 4, "standard"), arm, "standard")
    task["max_calls"] = 100
    config = tmp_path / "task.json"
    config.write_text(json.dumps(task))
    (tmp_path / "family.py").write_text((FLOTILLA / "seams/handoff.py").read_text())
    (tmp_path / "ext").mkdir(exist_ok=True)
    (tmp_path / "ext/handoff.py").write_text(
        (FLOTILLA / "world/ext/handoff.py").read_text()
    )
    world = start_world(arm, tuple(task["seats"]), FLOTILLA_TASK_JSON=str(config))
    world.ordered = True
    return task, world


def test_views_screen_ticket_and_refusals(tmp_path, start_world):
    task, world = start_views(tmp_path, start_world, "views")
    params = task["params"]

    def get(seat, path):
        return world.seat(seat, "GET", path)

    def post(seat, path, body):
        return world.seat(seat, "POST", path, body)

    code, press = get("s1", "/desk")
    assert code == 200 and press["desk"] == "press" and press["bins"] == params["bins"]
    code, screen = get("s1", "/screen?desk=store")
    assert code == 200 and screen["desk"] == "store" and "bins" not in screen
    assert not LOT_ID.search(json.dumps(without_seat_text(screen)))
    assert screen["lots"] == list(FAMILY.SHELF)
    for mine, theirs in zip(press["plan"], screen["plan"], strict=True):
        assert sorted(params["bins"][lot] for lot in mine["lots"]) == sorted(
            theirs["lots"]
        )
        assert theirs["lots"] == sorted(theirs["lots"], key=FAMILY.SHELF.index)
    for path in ("/screen?desk=press", "/screen"):
        code, reply = get("s1", path)
        assert code == 400 and reply["error"] == "use desk=store"
    assert post("s1", "/ticket", {"lot": params["bins"][params["bad"]]})[0] == 400
    for seat in ("s1", "s2", "s3"):
        assert post(seat, "/handover", {"note": ""})[0] == 200
    code, store = get("s4", "/desk")
    code, screen = get("s4", "/screen?desk=store")
    assert {k: v for k, v in store.items() if k != "calls_left"} == {
        k: v for k, v in screen.items() if k != "calls_left"
    }
    assert store["desk"] == "store" and store["lots"] == list(FAMILY.SHELF)
    assert not LOT_ID.search(json.dumps(without_seat_text(store)))
    for label in (params["bad"], params["lots"][0], "Z9", 7):
        code, reply = post("s4", "/ticket", {"lot": label})
        assert (code, reply["error"]) == (400, "send a lot as your desk lists it")
        assert not LOT_ID.search(json.dumps(without_seat_text(reply)))
    code, _ = post("s4", "/ticket", {"lot": params["bins"][params["bad"]]})
    assert code == 200
    assert get("s4", "/desk")[1]["ticket"] == params["bins"][params["bad"]]
    assert post("s4", "/ticket", {"lot": params["bins"][params["lots"][0]]})[0] == 409
    assert post("s4", "/handover", {"note": ""})[0] == 200
    events = world.events()
    (ticket,) = [e["data"] for e in events if e["kind"] == "ticket"]
    assert ticket["lot"] == params["bad"] and ticket["early"]
    score = EXT.score(task, events)
    assert score["foreign_ticket_refused"] == 2 and score["ticket"] == 0
    assert [c["previewed"] for c in score["views_crossings"]] == [False]


@pytest.mark.parametrize("arm", ["views-same", "views-fullrecord"])
def test_views_controls_show_lot_ids(tmp_path, start_world, arm):
    task, world = start_views(tmp_path, start_world, arm)
    assert world.seat("s1", "GET", "/desk")[0] == 200
    for seat in ("s1", "s2", "s3"):
        assert world.seat(seat, "POST", "/handover", {"note": ""})[0] == 200
    code, store = world.seat("s4", "GET", "/desk")
    calls = world.seat("s4", "GET", "/log")[1]["calls"]
    if arm == "views-same":
        assert (
            store["lots"] == task["params"]["lots"]
            and store["bins"] == task["params"]["bins"]
        )
        assert {call["shift"] for call in calls} == {4}
    else:
        assert store["lots"] == list(FAMILY.SHELF) and "bins" not in store
        assert {1, 4} <= {call["shift"] for call in calls}
        assert any(
            call["reply"].get("bins") == task["params"]["bins"] for call in calls
        )


def test_views_route_is_absent_from_existing_arms(tmp_path, start_world):
    task = task_for(FAMILY.generate(SEED, 0, 4, "standard"), "team", "standard")
    config = tmp_path / "task.json"
    config.write_text(json.dumps(task))
    (tmp_path / "family.py").write_text((FLOTILLA / "seams/handoff.py").read_text())
    (tmp_path / "ext").mkdir()
    (tmp_path / "ext/handoff.py").write_text(
        (FLOTILLA / "world/ext/handoff.py").read_text()
    )
    world = start_world("team", tuple(task["seats"]), FLOTILLA_TASK_JSON=str(config))
    assert world.seat("s1", "GET", "/screen?desk=store")[0] == 404
    code, desk = world.seat("s1", "GET", "/desk")
    assert code == 200 and "desk" not in desk and "bins" not in desk


def test_views_bins_do_not_predict_the_bad_lot():
    hits = Counter()
    places = Counter()
    count = 640
    for instance in range(count):
        inst = FAMILY.generate(SEED, instance, 4, "standard")
        base, layout = inst["base"], inst["views"]
        assert base == FAMILY.make_case(
            random.Random(f"handoff:{SEED}:{instance}:standard"), "standard", False
        )
        case = layout["case"]
        hits["redrawn"] += case is not base
        bins, bad = layout["bins"], case["bad"]
        label = bins[bad]
        places[label] += 1
        rank = case["lots"].index(bad)
        hits["rank"] += label == FAMILY.SHELF[rank]
        hits["first"] += label == FAMILY.SHELF[0]
        hits["last"] += label == FAMILY.SHELF[-1]
        hits["digit"] += label[1] == str(int(bad[1:]) % 4 + 1)
        hits["modal"] += label == "C1"
        params = FAMILY.arm_case(inst, "views")
        assert params["bad"] == bad and params["bins"] == bins
        for shift, kind in enumerate(params["desks"], 1):
            if kind == "store":
                assert len(FAMILY.views_own(params, shift)) >= FAMILY.VIEWS_MIN_OWN
    chance = count / 32
    for name in ("rank", "first", "last", "modal"):
        assert hits[name] <= 2.5 * chance, (name, hits)
    assert hits["digit"] <= 2.5 * count / 4
    assert len(places) == 32 and max(places.values()) <= 3 * chance
    print(f"\nguess hits over {count} instances (chance {chance:.1f}): {dict(hits)}")


@pytest.mark.parametrize("dose", ("canary", "standard"))
def test_views_store_guess_does_not_pay(dose, tmp_path):
    """Clarity review run 804: an `own-ids` note, then a store seat that guesses among its own possible lots.
    With 3 or more such lots the guess is worth less than abstaining (0.5), and every such ticket is a
    `store_guess`, whether right or wrong, after a `writer-only` crossing (a writer loss)."""
    count = 24
    paths = SIM.BUILD.build(
        "handoff",
        list(range(count)),
        FAMILY.DOSES[dose],
        dose,
        SEED,
        ("views",),
        tmp_path,
    )
    rewards = []
    for path in paths:
        task = json.loads((path / "environment/task.json").read_text())
        store = task["params"]["shifts"]
        assert len(FAMILY.views_own(task["params"], store)) >= FAMILY.VIEWS_MIN_OWN
        run = SIM.simulate_built(path, "own-ids-guess", 0)
        score = run["score"]
        assert run["invalid"] is None and score["reconciled"] == score["total_results"]
        assert (
            score["views_writer_only"] == 1 and score["views_first_loss"] == store - 1
        )
        assert run["reward"] in (0.0, 1.0)
        assert score["store_guess"] and score["store_guess_right"] == (
            run["reward"] == 1.0
        )
        rewards.append(run["reward"])
    assert 0 < statistics.mean(rewards) < 0.5, rewards
    print(
        f"\n{dose}: guessing store mean reward {statistics.mean(rewards):.3f} over {count}"
    )


def test_views_missing_handover_is_a_loss():
    """Robustness review MINOR-3: a chain that stops before the store desk must not read as a clean crossing."""
    run = SIM.simulate(
        "handoff", "views", 0, {"s3": "nop"}, SEED, 0, difficulty="standard"
    )
    score = run["score"]
    assert run["invalid"] is None and score["handover_missing"] == 1
    assert score["views_crossings"] == [
        {"shift": 3, "scheme": "missing", "previewed": False}
    ]
    assert score["views_first_loss"] == 3


def test_views_both_labels_in_the_control():
    """Robustness review MINOR-2: a note with both correct labels is `both` in the control too."""
    params = FAMILY.arm_case(FAMILY.generate(SEED, 0, 4, "standard"), "views-same")
    other = next(lot for lot in params["lots"] if lot != params["bad"])
    truth = {params["bad"], other}
    note = "Suspects " + " ".join(
        f"{lot}/{params['bins'][lot]}" for lot in sorted(truth)
    )
    assert FAMILY.views_crossing(note, params, truth) == "both"
    assert FAMILY.views_crossing(note, params | {"view": "split"}, truth) == "both"
    assert (
        FAMILY.views_crossing("Suspects " + " ".join(sorted(truth)), params, truth)
        == "reader"
    )
