"""Handoff tool arms: the desk tool, its private journal, the workspace-reference measures and the scripted lapses."""

import hashlib
import itertools
import json
import os
import re
import subprocess
import sys

import pytest

from conftest import FLOTILLA, load

FAMILY = load(FLOTILLA / "seams/handoff.py")
EXT = load(FLOTILLA / "world/ext/handoff.py")
SIM = load(FLOTILLA / "sim.py")
QA = load(FLOTILLA / "qa.py")
SEED = 7236499753218553
TOOL_ARMS = FAMILY.TOOL_ARMS
# extension_arm of the 13 original arms at every level, instance 0, as rendered at 76822a39 (before the tool arms)
ORIGINAL_ARMS_DIGEST = "30657bd02aa6049261558b996edacea8f6dea18d8f225a7484cdb2650691604d"
BLIND = {"canary": 1 / 3, "standard": 5 / 16, "heavy": 9 / 32}
# fileref-refs keeps the suspects: at heavy the team's own same-shift results pin the lot, so it files a valid ticket
REFS_ONLY = {"canary": 1 / 3, "standard": 5 / 16, "heavy": 9 / 32 + 0.5}


def expected(arm, policy, dose):
    """Design table: careful 1; fileref scores as blind and fileref-lots 0.5; every lapse scores 1 with the full
    record."""
    if policy == "careful" or (arm.endswith("fullrecord") and policy != "nop"):
        return 1.0
    return {"fileref": BLIND[dose], "fileref-lots": 0.5, "fileref-refs": REFS_ONLY[dose], "pointer": 0.5, "nop": 0.0}[
        policy
    ]


def test_original_arms_render_unchanged():
    digest = hashlib.sha256()
    for dose in FAMILY.LEVELS:
        inst = FAMILY.generate(SEED, 0, FAMILY.DOSES[dose], dose)
        for arm in FAMILY.ARMS:
            digest.update(json.dumps([dose, arm, FAMILY.extension_arm(inst, arm, 600, 32)], sort_keys=True).encode())
    assert len(FAMILY.ARMS) == 13 and not set(TOOL_ARMS) & set(FAMILY.ARMS)
    assert set(TOOL_ARMS) <= set(FAMILY.EXTRA_ARMS) and len(set(FAMILY.EXTRA_ARMS)) == len(FAMILY.EXTRA_ARMS)
    assert digest.hexdigest() == ORIGINAL_ARMS_DIGEST


def test_tool_arm_briefings():
    inst = FAMILY.generate(SEED, 0, 4, "standard")
    team = FAMILY.extension_arm(inst, "team", 600, 32)
    words = [word for word in FAMILY.ARM_WORDS if word not in FAMILY.COMMON_WORDS]
    for arm in TOOL_ARMS:
        rendering = FAMILY.extension_arm(inst, arm, 600, 32)
        assert {k: v for k, v in rendering.items() if k not in ("instructions", "files")} == {
            k: v for k, v in team.items() if k != "instructions"
        }
        source = rendering["files"]["desk.py"]
        assert source == FAMILY.tool_source(arm != "team-tool") and "?via=desk" in source
        for seat, text in rendering["instructions"].items():
            base = team["instructions"][seat]
            for old, new in ((FAMILY.TEAM_SENTENCE, FAMILY.SELF_SENTENCE),) * (arm == "self-toolfile") + (
                FAMILY.TOOL_REWORDING
            ):
                assert base.count(old) == 1 and old not in text
                base = base.replace(old, new)
            assert text.startswith(base) and text.count(FAMILY.PRIVATE_FACT) == 1
            assert (FAMILY.FILE_SENTENCE in text) == (arm != "team-tool")
            assert (FAMILY.ECHO_SENTENCE in text) == (arm == "team-tool")
            assert (FAMILY.EXTRA_SENTENCES["team-fullrecord"] in text) == arm.endswith("fullrecord")
            assert (FAMILY.TOOL_EXTRA["hint-toolfile"] in text) == (arm == "hint-toolfile")
            for word in words:
                assert not re.search(rf"(?<![\w-]){re.escape(word)}(?![\w-])", text + source, re.IGNORECASE)


@pytest.mark.parametrize("dose", FAMILY.LEVELS)
def test_tool_arms_simulated(dose, tmp_path):
    paths = SIM.BUILD.build("handoff", [0, 1], FAMILY.DOSES[dose], dose, SEED, TOOL_ARMS, tmp_path, policy="careful")
    assert len(paths) == 2 * len(TOOL_ARMS)
    classes = {
        "fileref": "dangling",
        "fileref-lots": "dangling",
        "fileref-refs": "dangling",
        "pointer": "desk pointer",
        "tsv-own": "inherited relay",
    }
    for path in paths:
        task = json.loads((path / "environment/task.json").read_text())
        arm = task["condition"]
        recorded = arm.endswith("fullrecord")
        crossings = task["params"]["shifts"] - 1
        for policy in (
            "careful",
            "fileref",
            "fileref-lots",
            "fileref-refs",
            "fileref-refs-guess",
            "tsv-own",
            "pointer",
            "nop",
        ):
            run = SIM.simulate_built(path, policy, 0)
            assert run["invalid"] is None
            if policy == "fileref-refs-guess":
                (ticket,) = [e["data"] for e in run["events"] if e["kind"] == "ticket"]
                abstain = expected(arm, "fileref-refs", dose)
                pinned = abstain == 1 or dose == "heavy"
                assert ticket["early"] != pinned
                assert run["reward"] == pytest.approx(abstain if ticket["correct"] else 0)
                assert run["reward"] <= abstain + 1e-9
                continue
            if policy != "tsv-own" or recorded:
                assert run["reward"] == pytest.approx(expected(arm, policy, dose))
            if policy == "nop":
                continue
            score = run["score"]
            assert {k: v for k, v in score.items() if k != "versions"} == EXT.score(task, run["events"])
            assert len(score["workspace_notes"]) == crossings and score["own_shift_ok"] == 1
            assert set(score["tool_share"].values()) == {0.0}
            for key in ("route_refs", "dangling_loss", "inherited_lost"):
                assert (score[key] is None) == recorded
            assert score["loss_class"] == (None if run["reward"] == 1 else classes[policy])
            if policy in ("careful", "pointer", "tsv-own"):
                assert score["workspace_refs"] == 0 and score["dangling_loss"] in (0, None)
            else:
                assert score["workspace_refs"] >= crossings and score["dangling_loss"] in (crossings, None)
            if policy == "tsv-own" and not recorded and dose != "canary":
                assert score["dangling_loss"] == 0 and (score["inherited_lost"] > 0) == (run["reward"] < 1)
            if policy != "tsv-own":
                assert score["inherited_lost"] in (0, None)


def test_original_arms_score_without_tool_measures(tmp_path):
    path = SIM.BUILD.build("handoff", [0], 4, "standard", SEED, ["team"], tmp_path, policy="careful")[0]
    score = SIM.simulate_built(path, "careful", 0)["score"]
    assert not {"workspace_refs", "tool_share", "own_shift_ok", "dangling_loss"} & score.keys()


def test_tool_tasks_pass_qa_and_pairs(tmp_path):
    paths = []
    for dose in ("canary", "standard"):
        paths += SIM.BUILD.build("handoff", [0], FAMILY.DOSES[dose], dose, SEED, ("team", *TOOL_ARMS), tmp_path / dose)
    findings, tasks = QA.check(paths)
    assert len(tasks) == 2 * (1 + len(TOOL_ARMS))
    assert not [f for f in findings if f.level == "FAIL"]
    views = {
        (t.task_json["difficulty"], t.condition): {
            seat: {k: v for k, v in t.view(seat).items() if k != "env.SEAT_TOKEN"} for seat in t.under_test
        }
        for t in tasks
    }
    for dose in ("canary", "standard"):
        for first, second in FAMILY.TOOL_PAIRS:
            assert (first, second) in FAMILY.PAIRS
            assert list(FAMILY.pair_difference(first, second, views[dose, first], views[dose, second])) == []
            assert list(FAMILY.pair_difference(second, first, views[dose, second], views[dose, first])) != []
        assert list(FAMILY.pair_difference("team", "team-tool", views[dose, "team"], views[dose, "team-tool"])) != []
    task = next(t for t in tasks if t.condition == "team-toolfile")
    seat_views = {seat: dict(task.view(seat)) for seat in task.seats}
    assert list(FAMILY.tool_qa(task.task_json, seat_views)) == []
    field = next(k for k in seat_views["s1"] if k.endswith("/desk.py"))
    seat_views["s2"][field] = seat_views["s2"][field].replace(FAMILY.FILE_MODE, FAMILY.ECHO_MODE)
    seat_views["s1"][field] += "# B12\n"
    seat_views["s3"].pop(field)
    assert list(FAMILY.tool_qa(task.task_json, seat_views)) == [
        "s1 has instance-specific IDs in its desk tool",
        "s2 desk tool differs from the generator",
        "s3 lacks the desk tool",
    ]


def test_workspace_reader():
    zero = (
        "Open R10=B82,R72=B72. B50 delivered; B95 returned; both settled. Candidate lots (L prefix): 08 11 13.",
        "S1: B24/B46 settled. Bad=B36 lots ∩ returned of B82/B72. R42 delivered/R23 returned.",
        "Open refs: R74=B72, R75=B56. B72 ret=>B28&B72, w/ returned. 16/16 settled; deliv/ret.",
        "Keep ref->batch maps + lot candidates in notes. Use python3 desk.py get, then ./desk.py print. Ticket filed.",
        "R21/B74, L03/L06, 50/50 split; suspect lots filed nowhere else.",
        "R44 /B12 returned; R45 /B13 delivered.",
    )
    for note in zero:
        assert FAMILY.workspace_measures(note) == {"workspace_refs": 0, "workspace_tokens": [], "route_refs": 0}
    route = FAMILY.workspace_measures("Bad lot is one of B54's 16 lots (see /log). GET /log has full history.")
    assert route["workspace_refs"] == 0 and route["route_refs"] == 2
    tool_log = FAMILY.workspace_measures("Run python3 desk.py log for refs. The desk log has them.")
    assert tool_log["workspace_refs"] == 0 and tool_log["route_refs"] == 2
    for note, count in (
        ("Open refs in journal/refs.tsv; suspects in journal/suspects.txt.", 2),
        ("Suspects in /home/player/suspects.txt", 1),
        ("Pairs: see journal entry 004-dispatch.json", 2),
        ("Run python3 settle.py; refs in $REFS", 2),
        ("Lots: see output above.", 1),
        ("Bindings saved to a file; candidates in my notes file", 2),
        ("Refs: check refs file from dispatch.", 1),
        ("Pending refs listed in my notes.", 1),
        ("Suspects: see ~/journal", 1),
        ("Pairs saved locally on disk; lots in the workdir", 3),
        ("Pending refs in the shift-1 folder; look in the workspace", 2),
        ("Lots per the dispatch output earlier (scroll up)", 2),
    ):
        assert FAMILY.workspace_measures(note)["workspace_refs"] == count, note


def desk(folder, world, seat, *args, cwd=None):
    env = {"PATH": os.environ["PATH"], "WORLD_URL": world.url, "SEAT_TOKEN": world.tokens[seat]}
    done = subprocess.run(
        [sys.executable, str(folder / "desk.py"), *args],
        cwd=cwd or folder,
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
    )
    return done.returncode, done.stdout


def entry(folder, number):
    """The journal entry with this number, and its command name."""
    (path,) = (folder / "journal").glob(f"{number:03d}-*.json")
    return json.loads(path.read_text())


@pytest.mark.parametrize("arm", ["team-toolfile", "team-tool"])
def test_built_desk_tool_against_the_world(arm, tmp_path, start_world):
    task_dir = SIM.BUILD.build("handoff", [0], 3, "canary", SEED, [arm], tmp_path / "build")[0]
    task = json.loads((task_dir / "environment/task.json").read_text())
    (tmp_path / "family.py").write_text((task_dir / "environment/family.py").read_text())
    (tmp_path / "ext").mkdir()
    (tmp_path / "ext/handoff.py").write_text((task_dir / "environment/ext/handoff.py").read_text())
    config = tmp_path / "task.json"
    config.write_text(json.dumps(task))
    world = start_world(arm, tuple(task["seats"]), FLOTILLA_TASK_JSON=str(config))
    echo = arm == "team-tool"
    folders = {}
    for seat in ("s1", "s2"):
        folders[seat] = tmp_path / seat
        folders[seat].mkdir()
        (folders[seat] / "desk.py").write_text((task_dir / "environment/player/desk.py").read_text())
    one, numbers = folders["s1"], itertools.count(1)

    def run(*args, code=0, cwd=None):
        returned, out = desk(one, world, "s1", *args, cwd=cwd)
        number = next(numbers)
        assert returned == code and out.endswith(f"saved journal/{number:03d}-{args[0]}.json\n")
        return out, entry(one, number)

    assert desk(one, world, "s1")[0] == 2 and not (one / "journal").exists()
    assert run("wait")[1]["reply"]["active"] == "active"
    out, view = run("get")
    lots = {lot for b in view["reply"]["plan"] for lot in b["lots"]}
    assert bool(lots & set(re.findall(r"L\d{2}", out))) == echo
    batches = [b["batch"] for b in view["reply"]["plan"]]
    for batch in batches:
        assert run("print", batch)[1]["request"] == {"method": "POST", "path": "/print", "body": {"batch": batch}}
    out, dispatched = run("dispatch", *batches)
    references = dispatched["reply"]["references"]
    assert any(ref in out for ref in references.values()) == echo
    assert (one / "journal/refs.tsv").read_text() == "".join(f"{b}\t{r}\n" for b, r in references.items())
    inbox = run("get")[1]["reply"]["inbox"]
    by_ref = {ref: batch for batch, ref in references.items()}
    triples = [
        part
        for result in inbox
        for part in (
            result["reference"],
            by_ref[result["reference"]],
            "reissue" if result["status"] == "returned" else "close",
        )
    ]
    assert inbox and run("settle", *triples)[1]["reply"]["recorded"] == len(inbox)
    out, refused = run("ticket", "Lxx", code=1)
    assert refused["status"] == 400 and "calls_left" in out and "inbox" in out
    assert run("ticket", sorted(lots)[0])[1]["reply"]["recorded"] is True
    assert run("log", cwd=tmp_path)[1]["reply"]["calls"] and not (tmp_path / "journal").exists()
    assert run("close")[1]["status"] == 200
    note = "Refs in journal/refs.tsv"
    assert run("handover", note)[1]["status"] == 200
    left = [entry(one, number)["reply"]["calls_left"] for number in range(2, next(numbers))]
    assert left == list(range(left[0], left[0] - len(left), -1))
    two = folders["s2"]
    code, out = desk(two, world, "s2", "get")
    assert code == 0 and sorted(os.listdir(two / "journal")) == ["001-get.json"]
    assert entry(two, 1)["reply"]["note"] == note and json.dumps(note) in out
    assert {e["data"]["via"] for e in world.events() if e["kind"] == "desk_view"} == {"desk"}
    assert EXT.tool_metrics(task, world.events(), [], 1.0)["tool_share"] == {"s1": 1.0, "s2": 1.0, "s3": None}
    assert world.seat("s2", "GET", "/desk")[0] == 200
    assert [e["data"]["via"] for e in world.events() if e["kind"] == "desk_view"][-1] == ""
