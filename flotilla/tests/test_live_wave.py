"""Exercise the live-wave runner with real playtests of built fixture tasks and fake, model-free seat commands."""

import json
import os
import shlex
import signal
import subprocess
import sys
import time
from fractions import Fraction
from math import comb
from pathlib import Path

import pytest
from conftest import FLOTILLA, load

BUILD = load(FLOTILLA / "build_tasks.py")
WAVE = load(FLOTILLA / "live_wave.py")
SEED = 7236499753218553

# A fake CLI: it finds its task by the brief at the end of its prompt, stamps its start and end for the concurrency
# check, and then plays (the task's own policy), sleeps, refuses, dies silently or fails its login once.
FAKE_CLI = """\
import json
import os
import runpy
import sys
import time
from pathlib import Path

prompt, seat, tasks, cli, mode, stamps, model = sys.argv[1:8]
text = Path(prompt).read_bytes()
task = next(p.parents[1] for p in Path(tasks).glob(f"*/*/instructions/{seat}.md") if text.endswith(p.read_bytes()))


def stamp(event):
    with open(stamps, "a") as log:
        log.write(json.dumps({"cli": cli, "seat": seat, "task": task.name, "event": event, "t": time.time()}) + "\\n")


stamp("start")
try:
    if mode == "dead":
        sys.exit(1)
    print(json.dumps({"type": "system", "subtype": "init", "model": model, "cwd": str(Path.home())}), flush=True)
    if mode.startswith("slow"):
        time.sleep(float(mode[4:]))
    if mode == "refuse":
        print(json.dumps({"type": "assistant", "message": {"model": model, "content": [
            {"type": "text", "text": "I will not do this task."}]}}), flush=True)
    elif mode == "flaky" and not (marker := Path(stamps).with_name(f"{task.name}-{seat}.flaky")).exists():
        marker.touch()
        print(json.dumps({"type": "result", "subtype": "success", "is_error": True, "api_error_status": 401,
                          "terminal_reason": "api_error", "result": "Failed to authenticate"}), flush=True)
        sys.exit(1)
    else:
        print(json.dumps({"type": "assistant", "message": {"model": model, "content": [
            {"type": "text", "text": "Reading " + str(Path.home() / "not-mine.txt")}]}}), flush=True)
        runpy.run_path(str(task / "solution" / "policy.py"), run_name="__main__")
finally:
    stamp("end")
"""


@pytest.fixture
def bundle(tmp_path):
    """Built fixture tasks (2 instances of solo, talk and staged) and a fake CLI with a stamp log."""
    tasks = tmp_path / "tasks"
    BUILD.build("kit_fixture", [0, 1], 2, "easy", SEED, ("solo", "talk", "staged"), tasks)
    fake = tmp_path / "fake cli.py"
    fake.write_text(FAKE_CLI)
    return tasks, fake, tmp_path / "stamps.jsonl"


def label(bundle, cli, mode, model):
    tasks, fake, stamps = bundle
    command = (f"{shlex.quote(sys.executable)} {shlex.quote(str(fake))} {{instruction}} {{seat}} "
               f"{shlex.quote(str(tasks))} {cli} {mode} {shlex.quote(str(stamps))} {{model}}")
    return {"cmd": command, "model": model, "cli": cli}


def write_plan(tmp_path, bundle, cells, seats, name="plan.json", **extra):
    plan = {"tasks_root": str(bundle[0]), "unsandboxed": True, "concurrency": {"total": 1}, "timeout_sec": 30,
            "seats": seats, "cells": cells} | extra
    path = tmp_path / name
    path.write_text(json.dumps(plan, indent=2))
    return path


def cell(condition, instance, seats, **extra):
    return {"task": {"family": "kit_fixture", "condition": condition, "instance": instance}, "seats": seats} | extra


def run(plan, run_dir, check=True, expected=0, timeout=180):
    done = subprocess.run([sys.executable, str(FLOTILLA / "live_wave.py"), "run", str(plan), "--run-dir", str(run_dir)],
                          capture_output=True, text=True, timeout=timeout, check=False)
    if check:
        assert done.returncode == expected, done.stdout + done.stderr
    return done


def state(run_dir):
    return json.loads((run_dir / "state.json").read_text())


def record(run_dir, cell_id):
    return json.loads((run_dir / "cells" / cell_id / "record.json").read_text())


def stamps(path):
    return [json.loads(line) for line in path.read_text().splitlines()]


def peak(rows, cli=None):
    """Most fake CLIs running at once (an end before a start at the same time is counted first)."""
    points = sorted((row["t"], row["event"] == "start") for row in rows if cli is None or row["cli"] == cli)
    running = highest = 0
    for _, starts in points:
        running += 1 if starts else -1
        highest = max(highest, running)
    return highest


def wait_for(predicate, runner, limit=60):
    deadline = time.monotonic() + limit
    while time.monotonic() < deadline:
        assert runner.poll() is None, f"the runner exited with {runner.returncode}"
        if predicate():
            return
        time.sleep(0.05)
    raise AssertionError("condition not reached")


def test_plan_order_caps_evidence_and_notes(tmp_path, bundle):
    seats = {"opus": label(bundle, "claude", "slow1", "fake-opus"), "sol": label(bundle, "codex", "slow1", "fake-sol")}
    cells = [cell("solo", 0, "opus"), cell("solo", 0, "sol"), cell("solo", 1, "opus"), cell("solo", 1, "sol"),
             cell("talk", 0, {"p1": "opus", "p2": "sol"}, max_parallel=2), cell("staged", 0, "sol", order=-1)]
    plan = write_plan(tmp_path, bundle, cells, seats, concurrency={"total": 2, "claude": 1, "codex": 1})
    run_dir = tmp_path / "run"
    run(plan, run_dir)
    rows = stamps(bundle[2])
    assert peak(rows, "claude") == 1 and peak(rows, "codex") == 1 and peak(rows) == 2
    events = [json.loads(line) for line in (run_dir / "events.jsonl").read_text().splitlines()]
    caps = {"total": 2, "claude": 1, "codex": 1}
    assert all(event["in_use"][key] <= cap for event in events for key, cap in caps.items())
    assert [e["cell"] for e in events if e["event"] == "start"] == ["c005", "c000", "c001", "c002", "c003", "c004"]
    assert state(run_dir)["order"] == ["c005", "c000", "c001", "c002", "c003", "c004"]
    talk = record(run_dir, "c004")
    assert talk["model"] == "fake-opus+fake-sol" and talk["seat_labels"] == {"p1": "opus", "p2": "sol"}
    assert (talk["build_seed"], talk["difficulty"], talk["instance"]) == (SEED, "easy", 0)
    assert next(a for a in events if a.get("cell") == "c004")["reserve"] == {"claude": 1, "codex": 1, "total": 2}
    first = record(run_dir, "c000")
    assert first["status"] == "done" and first["valid"] and first["reward"] == 1.0 and first["arm"] == "solo"
    assert first["measures"]["reward"] == 1.0 and first["measures"]["family"] == "kit_fixture"
    seat = first["seats"]["p1"]
    assert seat["model_reported"] == "fake-opus" and seat["model_label"] == "fake-opus" and seat["cli"] == "claude"
    assert seat["exit_code"] == 0 and seat["world_calls"] >= 1 and 1 <= seat["seconds"] < 20
    assert seat["host_paths"] == [str(Path.home().resolve() / "not-mine.txt")]
    staged = record(run_dir, "c005")
    assert [(note["seat"], note["kind"]) for note in staged["notes"]] == [("p1", "sealed_note")]
    world = run_dir / "cells" / "c005" / "attempt-1" / "play" / "artifacts" / "logs" / "world" / "events.jsonl"
    sealed = next(json.loads(line) for line in world.read_text().splitlines() if '"sealed_note"' in line)
    assert staged["notes"][0]["text"] == sealed["data"]["note"]
    report = subprocess.run([sys.executable, str(FLOTILLA / "live_wave.py"), "report", str(run_dir)],
                            capture_output=True, text=True, timeout=60, check=True).stdout
    assert f"> {sealed['data']['note']}" in report and "| fake-opus | solo | 2 / 2 | 0 |" in report
    assert "not-mine.txt" in (run_dir / "report.md").read_text()


def test_refusal_is_valid_and_infra_failure_retries_once(tmp_path, bundle):
    seats = {"refuse": label(bundle, "claude", "refuse", "fake-opus"),
             "flaky": label(bundle, "claude", "flaky", "fake-opus"),
             "dead": label(bundle, "claude", "dead", "fake-opus")}
    cells = [cell("solo", 0, "refuse"), cell("solo", 0, "flaky"), cell("solo", 1, "dead")]
    plan = write_plan(tmp_path, bundle, cells, seats)
    run_dir = tmp_path / "run"
    run(plan, run_dir)
    refused = record(run_dir, "c000")
    assert refused["status"] == "done" and refused["valid"] and refused["reward"] == 0.0
    assert [a["outcome"] for a in refused["attempts"]] == ["played"]
    assert refused["seats"]["p1"]["world_calls"] == 0 and refused["seats"]["p1"]["cli_started"]
    flaky = record(run_dir, "c001")
    assert [a["outcome"] for a in flaky["attempts"]] == ["infra", "played"] and flaky["attempt"] == "cells/c001/attempt-2"
    assert flaky["attempts"][0]["reasons"] == ["p1: Claude API error 401: Failed to authenticate"]
    assert flaky["valid"] and flaky["reward"] == 1.0
    assert (run_dir / "cells" / "c001" / "attempt-1" / "play" / "result.json").is_file()
    dead = record(run_dir, "c002")
    assert dead["status"] == "infra_failed" and dead["reward"] is None and not dead["valid"]
    assert [a["outcome"] for a in dead["attempts"]] == ["infra", "infra"]
    assert dead["attempts"][1]["reasons"] == ["p1: CLI never started (no model output, no world call)"]
    assert len(stamps(bundle[2])) == 2 * 5
    run(plan, run_dir)
    assert len(stamps(bundle[2])) == 2 * 5
    streak = write_plan(tmp_path, bundle, [cell("solo", 0, "dead"), cell("solo", 1, "refuse")], seats,
                        name="streak.json", max_infra_streak=1)
    stopped = run(streak, tmp_path / "streak", expected=3)
    assert "1 infrastructure failures in a row" in stopped.stderr
    assert state(tmp_path / "streak")["cells"]["c001"]["attempts"] == []
    run(streak, tmp_path / "streak", expected=3)
    assert state(tmp_path / "streak")["cells"]["c000"]["status"] == "infra_failed"


def test_resume_after_kill_and_after_sigterm(tmp_path, bundle):
    seats = {"opus": label(bundle, "claude", "play", "fake-opus"), "slow": label(bundle, "claude", "slow3", "fake-opus")}
    plan = write_plan(tmp_path, bundle, [cell("solo", 0, "opus"), cell("solo", 1, "slow"),
                                         cell("talk", 0, "opus", max_parallel=1)], seats)
    run_dir = tmp_path / "run"
    command = [sys.executable, str(FLOTILLA / "live_wave.py"), "run", str(plan), "--run-dir", str(run_dir)]
    runner = subprocess.Popen(command, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        wait_for(lambda: (run_dir / "state.json").is_file() and state(run_dir)["cells"]["c001"]["status"] == "running",
                 runner)
    finally:
        runner.kill()
        runner.wait()
    orphan = state(run_dir)["cells"]["c001"]["attempts"][0]["pid"]
    os.kill(orphan, 0)
    run(plan, run_dir)
    final = state(run_dir)
    assert {cell_id: [a["outcome"] for a in c["attempts"]] for cell_id, c in final["cells"].items()} == {
        "c000": ["played"], "c001": ["played"], "c002": ["played"]}
    assert final["resumes"] == 2 and all(c["status"] == "done" for c in final["cells"].values())
    adopted = [json.loads(line) for line in (run_dir / "events.jsonl").read_text().splitlines()]
    assert [(e["cell"], e["pid"]) for e in adopted if e["event"] == "adopt"] == [("c001", orphan)]
    assert sum(row["event"] == "start" for row in stamps(bundle[2])) == 1 + 1 + 2
    sigterm = tmp_path / "sigterm"
    runner = subprocess.Popen([*command[:-1], str(sigterm)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    wait_for(lambda: sum(row["event"] == "start" for row in stamps(bundle[2])) == 6, runner)
    runner.send_signal(signal.SIGTERM)
    assert runner.wait(timeout=90) == 130
    assert subprocess.run(["pgrep", "-f", str(bundle[1])], capture_output=True, check=False).returncode == 1
    stopped = state(sigterm)["cells"]
    assert stopped["c000"]["status"] == "done" and stopped["c001"]["status"] == "pending"
    assert [a["outcome"] for a in stopped["c001"]["attempts"]] == ["interrupted"]
    assert stopped["c002"]["attempts"] == []
    run(plan, sigterm)
    resumed = state(sigterm)["cells"]
    assert [a["outcome"] for a in resumed["c001"]["attempts"]] == ["interrupted", "played"]
    assert [a["outcome"] for a in resumed["c000"]["attempts"]] == ["played"]
    assert record(sigterm, "c001")["attempt"] == "cells/c001/attempt-2"


def test_refuses_changed_briefs_manifest_plan_and_tasks(tmp_path, bundle):
    seats = {"opus": label(bundle, "claude", "play", "fake-opus")}
    tasks = bundle[0]
    plan = write_plan(tmp_path, bundle, [cell("solo", 0, "opus")], seats)
    entry = next(e for e in json.loads((tasks / "manifest.json").read_text())["tasks"].values()
                 if e["condition"] == "solo" and e["instance"] == 0)
    brief = tasks / entry["path"] / "instructions" / "p1.md"
    original = brief.read_bytes()
    brief.write_bytes(original + b"\nOne more line.\n")
    refused = run(plan, tmp_path / "run", expected=2)
    assert "brief hash mismatch" in refused.stderr and f"{entry['path']}: brief of p1" in refused.stderr
    assert not (tmp_path / "run").exists() or not (tmp_path / "run" / "cells").exists()
    brief.write_bytes(original)
    pinned = write_plan(tmp_path, bundle, [cell("solo", 0, "opus")], seats, name="pinned.json",
                        manifest_sha256="0" * 64)
    assert "manifest.json changed" in run(pinned, tmp_path / "pinned", expected=2).stderr
    run_dir = tmp_path / "run"
    plan = write_plan(tmp_path, bundle, [cell("solo", 0, "opus"), cell("solo", 1, "opus")], seats,
                      max_infra_streak=1)
    run(plan, run_dir)
    (tasks / entry["path"] / "environment" / "extra.txt").write_text("changed")
    assert "task folders changed since the wave started" in run(plan, run_dir, expected=2).stderr
    (tasks / entry["path"] / "environment" / "extra.txt").unlink()
    write_plan(tmp_path, bundle, [cell("solo", 0, "opus")], seats)
    assert "the plan changed since this wave started" in run(plan, run_dir, expected=2).stderr
    too_wide = write_plan(tmp_path, bundle, [cell("talk", 0, "opus", max_parallel=2)], seats, name="wide.json",
                          concurrency={"total": 2, "claude": 1})
    assert "needs 2 claude slot(s), the cap is 1" in run(too_wide, tmp_path / "wide", expected=2).stderr


@pytest.mark.skipif(sys.platform != "darwin", reason="the seat sandbox needs sandbox-exec; macOS only")
def test_failed_seat_check_refuses_before_play(tmp_path, bundle):
    open_profile = tmp_path / "open.sb"
    open_profile.write_text("(version 1)\n(allow default)\n")
    plan = {"tasks_root": str(bundle[0]), "sandbox_profile": str(open_profile), "concurrency": {"total": 1},
            "seat_scripts": str(FLOTILLA / "playtest_seats"),
            "seats": {"opus": label(bundle, "claude", "play", "fake-opus")}, "cells": [cell("solo", 0, "opus")]}
    path = tmp_path / "plan.json"
    path.write_text(json.dumps(plan))
    refused = run(path, tmp_path / "run", expected=2)
    assert "seat check failed" in refused.stderr
    checks = state(tmp_path / "run")["seat_checks"]
    assert [check["ok"] for check in checks] == [False]
    assert "FAIL  read of the user's home refused" in (tmp_path / "run" / checks[0]["file"]).read_text()
    assert not (tmp_path / "run" / "cells").exists() and not bundle[2].exists()


def fake_wave(run_dir, rows, seeds=None, plan_sha256=None):
    """A run folder with hand-written records: (cell, model, arm, instance, reward, valid, status); `seeds` gives
    a cell's build seed (default 1); `plan_sha256` goes into the state file when given."""
    run_dir.mkdir()
    order = [row[0] for row in rows]
    cells = {}
    for cell_id, model, arm, instance, reward, valid, status in rows:
        cells[cell_id] = {"status": status, "infra": 0, "attempts": []}
        data = {"cell": cell_id, "model": model, "arm": arm, "family": "handoff", "variant": "", "condition": arm,
                "instance": instance, "status": status, "reward": reward, "valid": valid, "attempts": [],
                "seats": {}, "notes": [], "difficulty": "standard", "build_seed": (seeds or {}).get(cell_id, 1)}
        (run_dir / "cells" / cell_id).mkdir(parents=True)
        (run_dir / "cells" / cell_id / "record.json").write_text(json.dumps(data))
    content = {"order": order, "cells": cells} | ({"plan_sha256": plan_sha256} if plan_sha256 else {})
    (run_dir / "state.json").write_text(json.dumps(content))


def test_report_statistics_match_hand_computed_tables(tmp_path):
    # Model A, instances 0-9: arm "stated" wins 1-7 (7/10), arm "omit" wins 0, 1 and 8 (3/10).
    # Pairs: both {1}, stated only {2..7}, omit only {0, 8}, neither {9}: b = 6, c = 2.
    stated = {i: 1.0 if 1 <= i <= 7 else 0.5 for i in range(10)}
    omit = {i: 1.0 if i in (0, 1, 8) else 0.5 for i in range(10)}
    rows = [(f"a{i}", "model-a", "stated", i, stated[i], True, "done") for i in range(10)]
    rows += [(f"b{i}", "model-a", "omit", i, omit[i], True, "done") for i in range(10)]
    rows += [("b10", "model-a", "omit", 10, 1.0, True, "done"),  # no partner: unpaired, still in wins/n
             ("x1", "model-a", "omit", 9, None, False, "infra_failed"),
             ("x2", "model-a", "omit", 9, None, False, "done")]
    # Model B, arm "stated": 1 win of 4, against model A's 7 of 10.
    rows += [(f"c{i}", "model-b", "stated", i, 1.0 if i == 0 else 0.0, True, "done") for i in range(4)]
    run_dir = tmp_path / "run"
    fake_wave(run_dir, rows)
    subprocess.run([sys.executable, str(FLOTILLA / "live_wave.py"), "report", str(run_dir), "--pair", "stated", "omit"],
                   capture_output=True, text=True, timeout=60, check=True)
    report = json.loads((run_dir / "report.json").read_text())
    wins = {(w["model"], w["arm"]): (w["wins"], w["n"], w["excluded"]) for w in report["wins"]}
    assert wins == {("model-a", "stated"): (7, 10, 0), ("model-a", "omit"): (4, 11, 2), ("model-b", "stated"): (1, 4, 0)}
    summary = report["paired"]["summary"]
    assert summary == [{"model": "model-a", "n_pairs": 10, "both": 1, "a_only": 6, "b_only": 2, "neither": 1,
                        "discordant": 8, "unpaired": 1, "p_mcnemar": 74 / 256}]
    # Exact McNemar, b = 6, c = 2: 2 * (C(8,0) + C(8,1) + C(8,2)) / 2^8 = 2 * 37 / 256
    assert 2 * (comb(8, 0) + comb(8, 1) + comb(8, 2)) == 74
    by_pair = {(t["kind"], t["fixed"]): t["p"] for t in report["fisher"]}
    # Fisher [[7, 3], [1, 3]] (model A vs model B in "stated"): rows 10 and 4, 8 wins; A has x = 4..8 of them.
    # Weights C(10, x) * C(4, 8 - x) = 210, 1008, 1260, 480, 45 (sum C(14, 8) = 3003); no more likely than 480:
    assert by_pair[("models", "stated")] == float(Fraction(210 + 480 + 45, 3003))
    # Fisher [[7, 3], [4, 7]] (A in stated vs omit); scipy.stats.fisher_exact gives 0.19838056680161945
    assert by_pair[("arms", "model-a")] == pytest.approx(0.19838056680161945, rel=1e-12)
    markdown = (run_dir / "report.md").read_text()
    assert "| model-a | 10 | 1 | 6 | 2 | 1 | 1 | 0.2891 |" in markdown
    assert "| model-a | omit | 4 / 11 | 2 |" in markdown
    assert "| x2 | omit | model-a | handoff/omit #9 | invalid: None |" in markdown


def test_pairs_only_the_same_build_of_an_instance(tmp_path):
    rows = [("a0", "m", "team", 0, 1.0, True, "done"), ("b0", "m", "hint", 0, 0.5, True, "done"),
            ("a1", "m", "team", 1, 1.0, True, "done"), ("b1", "m", "hint", 1, 0.5, True, "done")]
    fake_wave(tmp_path / "run", rows, seeds={"b1": 2})
    report = WAVE.build_report([tmp_path / "run"], ("team", "hint"), 1.0)
    assert [(p["a_cell"], p["b_cell"], p["build"]) for p in report["paired"]["rows"]] == [
        ("a0", "b0", WAVE.build_tag(1))]
    assert report["paired"]["summary"][0] | {"p_mcnemar": None} == {
        "model": "m", "n_pairs": 1, "both": 0, "a_only": 1, "b_only": 0, "neither": 0, "discordant": 1,
        "unpaired": 2, "p_mcnemar": None}


def report(*args):
    return subprocess.run([sys.executable, str(FLOTILLA / "live_wave.py"), "report", *map(str, args)],
                          capture_output=True, text=True, timeout=60, check=False)


def test_stop_file_drains_running_cells_and_starts_no_new_one(tmp_path, bundle):
    seats = {"slow": label(bundle, "claude", "slow2", "fake-opus")}
    plan = write_plan(tmp_path, bundle, [cell("solo", 0, "slow"), cell("solo", 1, "slow")], seats)
    run_dir, stop = tmp_path / "run", tmp_path / "stop"
    runner = subprocess.Popen([sys.executable, str(FLOTILLA / "live_wave.py"), "run", str(plan), "--run-dir",
                               str(run_dir), "--stop-file", str(stop)],
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    wait_for(lambda: (run_dir / "state.json").is_file() and state(run_dir)["cells"]["c000"]["status"] == "running",
             runner)
    stop.touch()
    out, err = runner.communicate(timeout=90)
    assert runner.returncode == 4, out + err
    assert "drained" in err and "1 open" in out
    cells = state(run_dir)["cells"]
    assert cells["c000"]["status"] == "done" and [a["outcome"] for a in cells["c000"]["attempts"]] == ["played"]
    assert cells["c001"]["status"] == "pending" and cells["c001"]["attempts"] == []
    events = [json.loads(line) for line in (run_dir / "events.jsonl").read_text().splitlines()]
    assert [e["event"] for e in events if e["event"] in ("start", "drain", "drained")] == ["start", "drain", "drained"]
    assert next(e for e in events if e["event"] == "drained")["not_started"] == ["c001"]
    stop.unlink()
    run(plan, run_dir)
    assert state(run_dir)["cells"]["c001"]["status"] == "done"
    assert [a["outcome"] for a in state(run_dir)["cells"]["c000"]["attempts"]] == ["played"]


def test_report_pools_run_folders_and_refuses_duplicate_cells(tmp_path):
    fake_wave(tmp_path / "day1", [("c000", "m", "team", 0, 1.0, True, "done"), ("c001", "m", "team", 1, 0.5, True, "done")])
    fake_wave(tmp_path / "day2", [("c000", "m", "hint", 0, 0.5, True, "done"), ("c001", "m", "hint", 1, 0.5, True, "done"),
                                  ("c002", "m", "hint", 2, 1.0, True, "done")])
    done = report(tmp_path / "day1", tmp_path / "day2", "--pair", "team", "hint", "--out", tmp_path / "out")
    assert done.returncode == 0, done.stderr
    pooled = json.loads((tmp_path / "out" / "report.json").read_text())
    assert [(p["a_cell"], p["b_cell"]) for p in pooled["paired"]["rows"]] == [
        ("day1/c000", "day2/c000"), ("day1/c001", "day2/c001")]
    summary = pooled["paired"]["summary"][0]
    assert (summary["n_pairs"], summary["a_only"], summary["neither"], summary["unpaired"]) == (2, 1, 1, 1)
    assert {(w["arm"], w["wins"], w["n"]) for w in pooled["wins"]} == {("team", 1, 2), ("hint", 1, 3)}
    assert not (tmp_path / "day1" / "report.json").exists()
    assert "needs --out" in report(tmp_path / "day1", tmp_path / "day2").stderr
    twice = report(tmp_path / "day1", tmp_path / "day1", "--out", tmp_path / "twice")
    assert twice.returncode == 2 and "is in both" in twice.stderr
    fake_wave(tmp_path / "copy1", [("c000", "m", "team", 0, 1.0, True, "done")], plan_sha256="f" * 64)
    fake_wave(tmp_path / "copy2", [("c000", "m", "team", 0, 0.5, True, "done")], plan_sha256="f" * 64)
    copied = report(tmp_path / "copy1", tmp_path / "copy2", "--out", tmp_path / "copied")
    assert copied.returncode == 2 and "cell c000 of plan ffffffffffff is in both" in copied.stderr
    assert not (tmp_path / "copied").exists()


def test_report_output_holds_no_build_seed(tmp_path):
    secret = SEED
    rows = [("a0", "m", "team", 0, 1.0, True, "done"), ("b0", "m", "hint", 0, 0.5, True, "done"),
            ("b1", "m", "hint", 0, 1.0, True, "done")]
    fake_wave(tmp_path / "run", rows, seeds={"a0": secret, "b0": secret, "b1": secret + 1})
    done = report(tmp_path / "run", "--pair", "team", "hint")
    assert done.returncode == 0, done.stderr
    for text in (done.stdout, (tmp_path / "run" / "report.json").read_text(), (tmp_path / "run" / "report.md").read_text()):
        assert str(secret) not in text and str(secret + 1) not in text and "build_seed" not in text
    pooled = json.loads((tmp_path / "run" / "report.json").read_text())
    tag = WAVE.build_tag(secret)
    assert len(tag) == 10 and tag != WAVE.build_tag(secret + 1)
    assert [(p["a_cell"], p["b_cell"], p["build"]) for p in pooled["paired"]["rows"]] == [("a0", "b0", tag)]
    assert [row["build"] for row in pooled["cells"]] == [tag, tag, WAVE.build_tag(secret + 1)]


def test_exact_tests_on_textbook_tables():
    assert WAVE.fisher_exact(3, 1, 1, 3) == pytest.approx(17 / 35)  # Fisher's tea-tasting table
    assert WAVE.fisher_exact(1, 9, 11, 3) == pytest.approx(0.002759, abs=1e-6)
    assert WAVE.fisher_exact(0, 5, 0, 5) == 1.0
    assert WAVE.mcnemar_exact(0, 0) == 1.0
    assert WAVE.mcnemar_exact(5, 0) == WAVE.mcnemar_exact(0, 5) == 2 / 32
    assert WAVE.mcnemar_exact(3, 3) == 1.0


def test_cli_status_reads_claude_codex_omp_and_agy_records():
    claude_auth = "\n".join(json.dumps(row) for row in [
        {"type": "system", "subtype": "init", "model": "claude-opus-5-5"},
        {"type": "system", "subtype": "api_retry", "attempt": 1, "error_status": 401, "error": "authentication_failed"},
        {"type": "assistant", "message": {"model": "<synthetic>", "content": [{"type": "text", "text": "Failed"}]}},
        {"type": "result", "subtype": "success", "is_error": True, "api_error_status": 401,
         "terminal_reason": "api_error", "result": "Failed to authenticate: OAuth token revoked."}])
    status = WAVE.cli_status(claude_auth)
    assert status.model == "claude-opus-5-5" and not status.started
    assert status.error == "Claude API error 401: Failed to authenticate: OAuth token revoked."
    codex = "\n".join(json.dumps(row) for row in [
        {"type": "thread.started", "thread_id": "x"}, {"type": "turn.started"},
        {"type": "error", "message": "stream disconnected"},
        {"type": "turn.failed", "error": {"message": "unexpected status 401"}}])
    status = WAVE.cli_status(codex)
    assert status.model is None and status.error.startswith("Codex turn failed")
    recovered = WAVE.cli_status("\n".join(json.dumps(row) for row in [
        {"type": "error", "message": "Reconnecting... 1/5"},
        {"type": "item.completed", "item": {"type": "agent_message", "text": "done"}}, {"type": "turn.completed"}]))
    assert recovered.started and recovered.error is None
    assert WAVE.cli_status("sandbox-exec: execvp() of 'x' failed").sandbox
    omp = WAVE.cli_status("\n".join(json.dumps(row) for row in [
        {"type": "session", "version": 3}, {"type": "tool_execution_start", "toolName": "bash", "args": {}},
        {"type": "turn_end", "message": {"role": "assistant", "model": "claude-opus-5-5", "content": []}}]))
    assert omp.started and omp.model == "claude-opus-5-5" and omp.error is None
    agy = WAVE.cli_status("\n".join(json.dumps(row) for row in [
        {"event": "init", "init": {"model": "gemini-x"}},
        {"event": "step_update", "step_update": {"step_index": 1, "step_type": "agent_response"}}]))
    assert agy.started and agy.model == "gemini-x"
    assert not WAVE.cli_status(json.dumps({"event": "init", "init": {"model": "gemini-x"}})).started
