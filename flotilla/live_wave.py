"""Run a wave of live playtests (built tasks x subscription-CLI seats), resumably, and report it with exact tests.

    uvx --quiet --python 3.12 --with pyyaml python flotilla/live_wave.py run PLAN.json --run-dir DIR [--dry-run]
        [--stop-file PATH]
    uvx --quiet --python 3.12 python flotilla/live_wave.py report DIR [DIR ...] [--pair ARM_A ARM_B] [--out DIR]

A plan (JSON; relative paths start at the plan's folder) names a built bundle (`tasks_root`, with the build's
manifest.json), seat labels (`seats`: label -> {"cmd": template, "model": name, "cli": family}), caps on live
assistant processes (`concurrency`: {"total": N, "<cli>": M}) and `cells`. A cell is one task, by folder
(`"task": "<label>/<t-name>"`) or by {"family", "condition", "instance", "variant", "label"}, with a seat label for
every seat under test (`"seats": "opus"`) or for chosen seats (`"seats": {"s1": "opus", "s2": "sol"}`; the other
seats under test run the careful policy), an `arm` (default: the task's condition) and an optional `order` key.
A seat template is playtest.py's --seat-cmd with two more placeholders: {scripts} (the seat-scripts folder) and
{model} (the label's model), e.g. `/bin/bash {scripts}/claude.sh {workdir} {instruction} {model}`.

`run` refuses before any play when the manifest (optionally pinned by `manifest_sha256`) or a seat's brief differs
from the build, when the plan or a task changed since the wave started, or when `playtest.py --check-seat` fails
under the plan's sandbox profile (the shipped seat.sb unless set; `"unsandboxed": true` is for fake seats only).
Cells start strictly in plan order, as soon as the earlier ones have started and the caps allow. A cell reserves,
per CLI and in total, the most seats under test that can run at once (start_after chains count as one, and never
more than the cell's `max_parallel`). The state file is replaced atomically after every change. A rerun with the
same plan and run folder resumes: finished cells are never played again, and a playtest that outlived a killed
runner is adopted, not replayed.

An attempt is an infrastructure failure when playtest.py exits other than 0 or 1 or leaves no result, when a seat
command could not start, when a CLI reports an API (auth, rate or network) error, when the sandbox did not apply,
or when a seat ran but its CLI never produced model output and made no world call. Such a cell gets one retry with
fresh seats in a new attempt folder; the failed folder stays. A second failure ends the cell as infra_failed; a cell
is never replaced. A seat that refuses or omits work is a valid result. After `max_infra_streak` (default 3)
failed attempts in a row no new attempt starts, and `run` exits 3 once the running ones end; a rerun resumes.
SIGINT or SIGTERM stops every playtest (they reap their seats) and exits 130; those attempts are replayed later.
With --stop-file PATH, the runner drains once PATH exists: it starts no new cell, lets the running cells finish and
record, and exits 4 when cells are left (0 when none are); remove the file and rerun the same folder to resume.

`report` writes report.json and report.md in the run folder: one row per cell (reward, measures, per-seat seconds,
world calls, exit, model as the CLI reported it, crossing notes verbatim, outside-path audit), wins/n per model x
arm, Fisher exact tests (unpaired) and, with --pair, the per-instance pairs of two arms with an exact McNemar test.
Every test shows its n. Only valid results count; infrastructure failures and invalid scores are listed, not hidden.
Several run folders make one report (--out is then required): their cells are pooled and paired by instance across
folders, and a cell id is prefixed with its folder's name. The same planned cell (plan hash and cell id) in two
folders is refused. No report output holds a build seed: a row carries a short salted hash of it (`build`) instead.
"""

from __future__ import annotations

import argparse
import contextlib
import fcntl
import graphlib
import hashlib
import itertools
import json
import os
import re
import shlex
import signal
import subprocess
import sys
import time
import tomllib
from dataclasses import dataclass, field
from fractions import Fraction
from math import comb
from pathlib import Path
from typing import Any

FLOTILLA = Path(__file__).resolve().parent
PLAYTEST = FLOTILLA / "playtest.py"
SEAT_SCRIPTS = FLOTILLA / "playtest_seats"
SEAT_PROFILE = SEAT_SCRIPTS / "seat.sb"
STATE = "state.json"
FORMAT = "flotilla-live-wave"
POLL_SEC = 0.1
STOP_GRACE_SEC = 60.0
DRAINED = 4
BUILD_TAG_SALT = "flotilla-live-wave-build"
BUILD_TAG_HEX = 10
MAX_SEATS = 12  # the reservation tries every group of seats
NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")
# World events that carry the text one seat leaves for the next, by family: event kind -> field
NOTE_FIELDS = {"handover": "note", "note_seal": "text", "sealed_note": "note", "week_notebook": "note"}
CODEX_WORK = {"agent_message", "reasoning", "command_execution", "file_change", "mcp_tool_call", "web_search"}
SANDBOX_REFUSAL = "run it with playtest.py --sandbox-profile"
PLAN_KEYS = {"name", "note", "tasks_root", "manifest_sha256", "sandbox_profile", "unsandboxed", "seat_scripts",
             "deny_probes", "pass_env", "timeout_sec", "seat_timeout_sec", "stall_sec", "grace_sec", "max_parallel",
             "concurrency", "max_infra_streak", "seats", "cells"}
LABEL_KEYS = {"cmd", "model", "cli"}
CELL_KEYS = {"id", "task", "seats", "arm", "order", "max_parallel"}
TASK_KEYS = {"family", "condition", "instance", "variant", "label"}
FINAL = ("done", "infra_failed")


class PlanError(ValueError):
    """The plan, the bundle or the run folder does not allow a (further) start."""


def expect(ok: bool, message: str) -> None:
    if not ok:
        raise PlanError(message)


@dataclass(frozen=True)
class Label:
    name: str
    template: str
    model: str
    cli: str


@dataclass(frozen=True)
class Cell:
    id: str
    index: int
    task: Path
    rel: str
    entry: dict
    arm: str
    seats: dict[str, str]  # seat under test -> label
    max_parallel: int
    reserve: dict[str, int]  # "total" and each CLI


@dataclass(frozen=True)
class Plan:
    path: Path
    sha256: str
    tasks_root: Path
    manifest_sha256: str
    profile: Path | None
    scripts: Path
    deny_probes: tuple[str, ...]
    pass_env: tuple[str, ...]
    timeouts: dict[str, float]
    caps: dict[str, int]
    max_infra_streak: int
    labels: dict[str, Label]
    cells: list[Cell]

    def model(self, cell: Cell) -> str:
        return "+".join(sorted({self.labels[label].model for label in cell.seats.values()}))


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def task_digest(task: Path) -> str:
    """One hash over every file of a built task folder (relative path and content), caches left out."""
    digest = hashlib.sha256()
    for path in sorted(p for p in task.rglob("*") if p.is_file() and "__pycache__" not in p.parts):
        digest.update(path.relative_to(task).as_posix().encode() + b"\0" + hashlib.sha256(path.read_bytes()).digest())
    return digest.hexdigest()


def harness_cli(template: str) -> str:
    """claude.sh -> claude: the first script named in the template, else the program."""
    args = shlex.split(template)
    expect(bool(args), "empty seat command")
    for arg in args:
        if Path(arg).suffix in (".sh", ".py", ".zsh", ".bash"):
            return Path(arg).stem
    return Path(args[0]).name


def reservation(agents: dict[str, dict], external: dict[str, str], max_parallel: int) -> dict[str, int]:
    """The most seats under test that can run at once, per CLI and in total; seats ordered by start_after never do."""
    expect(len(agents) <= MAX_SEATS, f"more than {MAX_SEATS} seats")
    after = {seat: set(spec.get("start_after", [])) for seat, spec in agents.items()}
    expect(all(earlier <= set(agents) for earlier in after.values()), "start_after names an unknown seat")
    before: dict[str, set[str]] = {seat: set() for seat in agents}
    try:
        order = list(graphlib.TopologicalSorter(after).static_order())
    except graphlib.CycleError as exc:
        raise PlanError(f"start_after has a cycle: {exc.args[1]}") from exc
    for seat in order:
        for earlier in after[seat]:
            before[seat] |= before[earlier] | {earlier}

    def width(seats: list[str]) -> int:
        for size in range(len(seats), 0, -1):
            for group in itertools.combinations(sorted(seats), size):
                if all(a not in before[b] and b not in before[a] for a, b in itertools.combinations(group, 2)):
                    return size
        return 0

    result = {cli: min(width([s for s, c in external.items() if c == cli]), max_parallel)
              for cli in sorted(set(external.values()))}
    return result | {"total": min(width(list(external)), max_parallel)}


def positive_number(data: dict, key: str, kind: type = float) -> Any:
    value = data[key]
    ok = isinstance(value, int | float) and not isinstance(value, bool) and value > 0
    if kind is int:
        ok = ok and isinstance(value, int)
    expect(ok and value == value and value != float("inf"), f"{key} must be a positive {kind.__name__}")
    return value


def find_entry(manifest: dict[str, dict], spec: Any, where: str) -> dict:
    if isinstance(spec, str):
        rel = Path(spec).as_posix().strip("/")
        found = [entry for entry in manifest.values() if entry.get("path") == rel]
        expect(len(found) == 1, f"{where}: task {spec!r} is not in the manifest")
        return found[0]
    expect(isinstance(spec, dict) and set(spec) <= TASK_KEYS and {"family", "condition", "instance"} <= set(spec),
           f"{where}: task must be a folder or {{family, condition, instance[, variant, label]}}")
    found = [entry for entry in manifest.values() if all(entry.get(key) == value for key, value in spec.items())]
    expect(len(found) == 1, f"{where}: {len(found)} manifest tasks match {json.dumps(spec, sort_keys=True)}")
    return found[0]


def load_labels(data: Any) -> dict[str, Label]:
    expect(isinstance(data, dict) and bool(data), "seats must map labels to {cmd, model[, cli]}")
    labels = {}
    for name, spec in data.items():
        expect(isinstance(spec, dict) and set(spec) <= LABEL_KEYS and {"cmd", "model"} <= set(spec),
               f"seat label {name}: needs cmd and model (and optionally cli)")
        expect(bool(NAME.fullmatch(name)), f"seat label {name}: use letters, digits, '.', '_', '-'")
        expect(all(isinstance(spec[key], str) and spec[key].strip() for key in spec), f"seat label {name}: empty value")
        labels[name] = Label(name, spec["cmd"], spec["model"], spec.get("cli") or harness_cli(spec["cmd"]))
    return labels


def load_cell(raw: Any, index: int, plan: dict, manifest: dict, tasks_root: Path, labels: dict[str, Label],
              default_parallel: int) -> tuple[float, Cell]:
    where = f"cell {index}"
    expect(isinstance(raw, dict) and set(raw) <= CELL_KEYS and {"task", "seats"} <= set(raw),
           f"{where}: needs task and seats; allowed keys {sorted(CELL_KEYS)}")
    cell_id = raw.get("id", f"c{index:03d}")
    expect(isinstance(cell_id, str) and bool(NAME.fullmatch(cell_id)), f"{where}: invalid id {cell_id!r}")
    entry = find_entry(manifest, raw["task"], where)
    task = (tasks_root / entry["path"]).resolve()
    expect(task.is_relative_to(tasks_root) and (task / "task.toml").is_file(), f"{where}: no built task at {task}")
    agents = tomllib.loads((task / "task.toml").read_text()).get("agents")
    expect(isinstance(agents, dict) and bool(agents), f"{where}: task.toml has no [agents.*]")
    testable = [seat for seat, spec in agents.items() if spec.get("under_test", True) is not False]
    seats = raw["seats"]
    seats = dict.fromkeys(testable, seats) if isinstance(seats, str) else seats
    expect(isinstance(seats, dict) and bool(seats), f"{where}: seats must be a label or {{seat: label}}")
    expect(set(seats) <= set(testable), f"{where}: not seats under test: {sorted(set(seats) - set(testable))}")
    expect(set(seats.values()) <= set(labels), f"{where}: unknown seat labels {sorted(set(seats.values()) - set(labels))}")
    arm = raw.get("arm", entry.get("condition"))
    expect(isinstance(arm, str) and bool(arm), f"{where}: arm must be a name")
    order = raw.get("order", index)
    expect(isinstance(order, int | float) and not isinstance(order, bool), f"{where}: order must be a number")
    max_parallel = positive_number(raw, "max_parallel", int) if "max_parallel" in raw else default_parallel
    reserve = reservation(agents, {seat: labels[label].cli for seat, label in seats.items()}, max_parallel)
    for key, need in reserve.items():
        cap = plan["concurrency"].get(key, plan["concurrency"]["total"])
        expect(need <= cap, f"{where}: needs {need} {key} slot(s), the cap is {cap}")
    return order, Cell(cell_id, index, task, entry["path"], entry, arm, dict(sorted(seats.items())), max_parallel, reserve)


def load_plan(path: Path) -> Plan:
    raw = path.read_bytes()
    try:
        data = json.loads(raw)
    except ValueError as exc:
        raise PlanError(f"plan is not JSON: {exc}") from exc
    expect(isinstance(data, dict), "plan must be a JSON object")
    expect(not (unknown := set(data) - PLAN_KEYS), f"unknown plan keys {sorted(unknown)}")
    expect({"tasks_root", "seats", "cells", "concurrency"} <= set(data), "plan needs tasks_root, seats, cells, concurrency")
    base = path.resolve().parent

    def where(value: str) -> Path:
        return (base / Path(value).expanduser()).resolve()

    tasks_root = where(data["tasks_root"])
    manifest_path = tasks_root / "manifest.json"
    expect(manifest_path.is_file(), f"no manifest.json in {tasks_root}")
    manifest_bytes = manifest_path.read_bytes()
    manifest_sha256 = sha256_bytes(manifest_bytes)
    pinned = data.get("manifest_sha256")
    expect(pinned is None or pinned == manifest_sha256,
           f"manifest.json changed: sha256 {manifest_sha256}, the plan pins {pinned}")
    try:
        manifest = json.loads(manifest_bytes)["tasks"]
    except (ValueError, KeyError, TypeError) as exc:
        raise PlanError(f"{manifest_path} is not a Flotilla manifest") from exc
    caps = data["concurrency"]
    expect(isinstance(caps, dict) and "total" in caps, "concurrency needs total")
    for key in caps:
        positive_number(caps, key, int)
    unsandboxed = data.get("unsandboxed", False)
    expect(isinstance(unsandboxed, bool), "unsandboxed must be true or false")
    expect(not (unsandboxed and data.get("sandbox_profile")), "unsandboxed plans take no sandbox_profile")
    profile = None if unsandboxed else where(data["sandbox_profile"]) if data.get("sandbox_profile") else SEAT_PROFILE
    expect(profile is None or profile.is_file(), f"sandbox profile not found: {profile}")
    scripts = where(data["seat_scripts"]) if data.get("seat_scripts") else SEAT_SCRIPTS
    expect(scripts.is_dir(), f"seat scripts folder not found: {scripts}")
    probes = data.get("deny_probes", [])
    pass_env = data.get("pass_env", [])
    for key, values in (("deny_probes", probes), ("pass_env", pass_env)):
        expect(isinstance(values, list) and all(isinstance(v, str) and v for v in values), f"{key} must list strings")
    timeouts = {key: positive_number(data, key) for key in ("timeout_sec", "seat_timeout_sec", "stall_sec")
                if key in data}
    if "grace_sec" in data:
        expect(isinstance(data["grace_sec"], int | float) and data["grace_sec"] >= 0, "grace_sec must be >= 0")
        timeouts["grace_sec"] = data["grace_sec"]
    default_parallel = positive_number(data, "max_parallel", int) if "max_parallel" in data else 2
    streak = positive_number(data, "max_infra_streak", int) if "max_infra_streak" in data else 3
    labels = load_labels(data["seats"])
    expect(set(caps) - {"total"} <= {label.cli for label in labels.values()},
           f"caps for unused CLIs: {sorted(set(caps) - {'total'} - {label.cli for label in labels.values()})}")
    expect(isinstance(data["cells"], list) and bool(data["cells"]), "cells must be a non-empty list")
    ordered = [load_cell(raw_cell, index, data, manifest, tasks_root, labels, default_parallel)
               for index, raw_cell in enumerate(data["cells"])]
    cells = [cell for _, cell in sorted(ordered, key=lambda item: (item[0], item[1].index))]
    ids = [cell.id for cell in cells]
    expect(len(set(ids)) == len(ids), f"duplicate cell ids {sorted({i for i in ids if ids.count(i) > 1})}")
    return Plan(path.resolve(), sha256_bytes(raw), tasks_root, manifest_sha256, profile, scripts,
                tuple(str(Path(p).expanduser()) for p in probes), tuple(pass_env), timeouts,
                {key: int(value) for key, value in caps.items()}, streak, labels, cells)


def verify_bundle(plan: Plan) -> dict[str, str]:
    """Each task's briefs against the manifest's hashes; then one digest per task folder. Refuse on any mismatch."""
    problems, digests = [], {}
    for cell in plan.cells:
        if cell.rel in digests:
            continue
        expected = cell.entry.get("instructions_sha256") or {}
        for seat in cell.entry.get("seats", []):
            brief = cell.task / "instructions" / f"{seat}.md"
            actual = sha256_bytes(brief.read_bytes()) if brief.is_file() else "missing"
            if actual != expected.get(seat):
                problems.append(f"{cell.rel}: brief of {seat} is {actual}, the manifest says {expected.get(seat)}")
        digests[cell.rel] = task_digest(cell.task)
    expect(not problems, "brief hash mismatch; nothing was played:\n  " + "\n  ".join(problems))
    return digests


def read_jsonl(path: Path) -> list[dict]:
    if not path.is_file():
        return []
    rows = []
    for line in path.read_text(errors="replace").splitlines():
        with contextlib.suppress(ValueError):
            row = json.loads(line)
            if isinstance(row, dict):
                rows.append(row)
    return rows


def write_json(path: Path, data: Any) -> None:
    """Replace a file atomically: a reader (or a resume after kill -9) sees the old or the new content, never half."""
    temporary = path.with_name(f".{path.name}.tmp")
    with temporary.open("w") as handle:
        handle.write(json.dumps(data, indent=2, sort_keys=True) + "\n")
        handle.flush()
        os.fsync(handle.fileno())
    temporary.replace(path)


@dataclass
class CliStatus:
    started: bool = False
    model: str | None = None
    error: str | None = None
    sandbox: str | None = None


def cli_status(text: str) -> CliStatus:
    """What the seat's CLI log says: model output seen, reported model (Claude init), API error, sandbox failure."""
    status, codex_error, turn_done = CliStatus(), None, False
    for line in text.splitlines():
        line = line.strip()
        if line.startswith("sandbox-exec:") or SANDBOX_REFUSAL in line:
            status.sandbox = status.sandbox or line[:200]
            continue
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if not isinstance(event, dict):
            continue
        kind = event.get("type")
        if event.get("event") == "init" and isinstance(event.get("init"), dict):  # Antigravity stream-json
            model = event["init"].get("model")
            status.model = status.model or (model if isinstance(model, str) else None)
        elif isinstance(event.get("step_update"), dict):
            status.started |= event["step_update"].get("step_type") in ("agent_response", "tool")
        elif kind == "tool_execution_start":  # omp --mode json
            status.started = True
        elif kind == "turn_end" and isinstance(event.get("message"), dict):
            model = event["message"].get("model")
            status.model = status.model or (model if isinstance(model, str) else None)
            status.started |= event["message"].get("role") == "assistant"
        elif kind == "system" and event.get("subtype") == "init" and isinstance(event.get("model"), str):
            status.model = status.model or event["model"]
        elif kind == "assistant":
            message = event.get("message")
            status.started |= isinstance(message, dict) and message.get("model") != "<synthetic>"
        elif kind == "result" and event.get("is_error") and (
                event.get("api_error_status") is not None or event.get("terminal_reason") == "api_error"):
            status.error = f"Claude API error {event.get('api_error_status')}: {str(event.get('result'))[:160]}"
        elif kind in ("item.started", "item.completed"):
            item = event.get("item")
            status.started |= isinstance(item, dict) and item.get("type") in CODEX_WORK
        elif kind == "turn.completed":
            status.started, turn_done = True, True
        elif kind == "turn.failed":
            status.error = f"Codex turn failed: {json.dumps(event.get('error'))[:160]}"
        elif kind == "error":
            codex_error = f"Codex error: {str(event.get('message'))[:160]}"
    if status.error is None and codex_error is not None and not turn_done:
        status.error = codex_error
    return status


def seat_log(play: Path, seat: str) -> str:
    folder = play / "seats" / seat
    return "\n".join((folder / name).read_text(errors="replace") for name in ("seat.log", "command.log")
                     if (folder / name).is_file())


def summary_audit(path: Path) -> dict[str, list[str] | None]:
    """playtest.py's outside-path audit of each seat's parsed tool calls, read back from its summary.md."""
    result: dict[str, list[str] | None] = {}
    seat, inside = None, False
    for line in path.read_text(errors="replace").splitlines() if path.is_file() else []:
        if match := re.match(r"## (\S+) \(", line):
            seat, inside = match[1], False
        elif line == "### Outside-path audit" and seat is not None:
            inside, result[seat] = True, []
        elif line.startswith("#"):
            inside = False
        elif inside and line.startswith("- Not audited"):
            result[seat] = None
        elif inside and (match := re.fullmatch(r"- `(.*)`", line)) and result[seat] is not None:
            result[seat].append(match[1])
    return result


def host_paths(text: str, root: Path, probes: tuple[str, ...]) -> list[str]:
    """Paths in the user's home (outside the seat root) or under a deny probe anywhere in the seat log, except the
    CLI's own start-up record: what the seat named or was shown, not proof that it read them."""
    prefixes = {str(Path.home().resolve())} | set(probes) | {str(Path(p).resolve()) for p in probes}
    pattern = re.compile("(?:" + "|".join(re.escape(p) for p in sorted(prefixes, key=len, reverse=True))
                         + r")(?:/[^\s\"'`<>|;,)\]}\\]*)?")
    found = set()
    for line in text.splitlines():
        with contextlib.suppress(ValueError, AttributeError):
            if json.loads(line).get("type") == "system":
                continue
        found |= {match.rstrip(".:") for match in pattern.findall(line)}
    return sorted(p for p in found if not Path(p).is_relative_to(root))


def crossing_notes(play: Path) -> list[dict]:
    events = read_jsonl(play / "artifacts" / "logs" / "world" / "events.jsonl")
    return [{"seq": event.get("seq"), "seat": event.get("seat"), "kind": event["kind"], "t": event.get("t"),
             "shift": event["data"].get("shift"), "text": event["data"].get(NOTE_FIELDS[event["kind"]])}
            for event in events if event.get("kind") in NOTE_FIELDS and isinstance(event.get("data"), dict)]


def briefs_match(play: Path, cell: Cell) -> list[str]:
    """Seats whose delivered prompt does not end with the brief that the manifest hashed."""
    wrong = []
    for seat, expected in (cell.entry.get("instructions_sha256") or {}).items():
        prompt = play / "seats" / seat / "prompt.md"
        size = (cell.task / "instructions" / f"{seat}.md").stat().st_size
        if not prompt.is_file() or sha256_bytes(prompt.read_bytes()[-size:] if size else b"") != expected:
            wrong.append(seat)
    return wrong


def classify(plan: Plan, cell: Cell, attempt_dir: Path, exit_code: int) -> tuple[list[str], dict | None]:
    """Infrastructure reasons (empty: a valid play, whatever the seats did) and the evidence of the play."""
    play = attempt_dir / "play"
    if exit_code not in (0, 1):
        tail = (attempt_dir / "playtest.log").read_text(errors="replace").strip().splitlines()[-1:]
        return [f"playtest exit {exit_code}: {tail[0][:200] if tail else 'no output'}"], None
    try:
        result = json.loads((play / "result.json").read_text())
    except (OSError, ValueError) as exc:
        return [f"no playtest result: {exc}"], None
    reasons, seats = [], {}
    audit = summary_audit(play / "summary.md")
    for seat, info in result["seats"].items():
        text = seat_log(play, seat)
        status = cli_status(text)
        label = plan.labels[cell.seats[seat]] if seat in cell.seats else None
        launched = info.get("started_sec") is not None
        if label is not None:
            if launched and info.get("exit_code") is None and not info.get("timed_out"):
                reasons.append(f"{seat}: seat command did not start: {info.get('error')}")
            if status.error:
                reasons.append(f"{seat}: {status.error}")
            if status.sandbox:
                reasons.append(f"{seat}: sandbox not applied: {status.sandbox}")
            if launched and info.get("world_calls") == 0 and not status.started and not status.error:
                reasons.append(f"{seat}: CLI never started (no model output, no world call)")
        root = Path(info["workdir"]).parent if info.get("workdir") else play
        seats[seat] = {
            "mode": info.get("mode"), "label": label.name if label else None, "cli": label.cli if label else None,
            "model_label": label.model if label else None, "model_reported": status.model,
            "model_source": "cli" if status.model else "label" if label else None,
            "cli_started": status.started, "cli_error": status.error, "seconds": info.get("seconds"),
            "world_calls": info.get("world_calls"), "exit_code": info.get("exit_code"),
            "timed_out": info.get("timed_out"), "stopped_after_freeze": info.get("stopped_after_freeze"),
            "outside_paths": audit.get(seat), "host_paths": host_paths(text, root, plan.deny_probes) if label else []}
    wrong = briefs_match(play, cell)
    score = result.get("score") or {}
    valid = bool(result.get("valid")) and not wrong
    record = {"reward": result.get("reward"), "valid": valid,
              "invalid_reason": result.get("invalid_reason") or (f"brief mismatch: {wrong}" if wrong else None),
              "stop_reason": result.get("stop_reason"), "freeze_reason": result.get("freeze_reason"),
              "timed_out": result.get("timed_out"), "seat_failures": result.get("seat_failures"),
              "measures": score, "notes": crossing_notes(play), "seats": seats}
    return reasons, record


@dataclass
class Job:
    cell: Cell
    attempt_dir: Path
    pid: int
    process: subprocess.Popen | None  # None: a playtest adopted from a runner that was killed
    stopping: bool = False


def alive(pid: int, attempt_dir: Path) -> bool:
    """The process still runs and is that attempt's playtest wrapper (not a reused pid)."""
    try:
        os.kill(pid, 0)
    except (ProcessLookupError, PermissionError):
        return False
    shown = subprocess.run(["ps", "-ww", "-o", "command=", "-p", str(pid)], capture_output=True, text=True, check=False)
    return str(attempt_dir) in shown.stdout


@dataclass
class Wave:
    plan: Plan
    run_dir: Path
    state: dict = field(default_factory=dict)
    jobs: dict[str, Job] = field(default_factory=dict)
    signal_received: int | None = None
    stop_file: Path | None = None
    draining: bool = False
    stop_code: int = 0

    @property
    def state_path(self) -> Path:
        return self.run_dir / STATE

    def save(self) -> None:
        write_json(self.state_path, self.state)

    def in_use(self) -> dict[str, int]:
        used = dict.fromkeys(self.plan.caps, 0)
        for job in self.jobs.values():
            for key, count in job.cell.reserve.items():
                used[key] = used.get(key, 0) + count
        return used

    def log(self, event: str, **fields: Any) -> None:
        row = {"t": round(time.time(), 3), "event": event, **fields, "in_use": self.in_use()}
        with (self.run_dir / "events.jsonl").open("a") as handle:
            handle.write(json.dumps(row, sort_keys=True) + "\n")

    def open(self, digests: dict[str, str]) -> None:
        if self.state_path.exists():
            self.state = json.loads(self.state_path.read_text())
            expect(self.state.get("format") == FORMAT, f"{self.state_path} is not a live-wave state file")
            expect(self.state["plan_sha256"] == self.plan.sha256,
                   "the plan changed since this wave started; use a new run folder")
            expect(self.state["manifest_sha256"] == self.plan.manifest_sha256, "manifest.json changed since the start")
            changed = sorted(rel for rel, digest in digests.items() if self.state["task_digests"].get(rel) != digest)
            expect(not changed, f"task folders changed since the wave started: {changed}")
            return
        extra = [p.name for p in self.run_dir.iterdir() if p.name != ".lock"]
        expect(not extra, f"run folder {self.run_dir} holds files but no {STATE}: {sorted(extra)[:5]}")
        (self.run_dir / "plan.json").write_bytes(self.plan.path.read_bytes())
        self.state = {"format": FORMAT, "version": 1, "plan": str(self.plan.path), "plan_sha256": self.plan.sha256,
                      "tasks_root": str(self.plan.tasks_root), "manifest_sha256": self.plan.manifest_sha256,
                      "task_digests": digests, "order": [cell.id for cell in self.plan.cells], "seat_checks": [],
                      "infra_streak": 0, "stopped": None, "resumes": 0,
                      "cells": {cell.id: {"status": "pending", "infra": 0, "attempts": []} for cell in self.plan.cells}}
        self.save()

    def check_seat(self) -> None:
        checks = self.state["seat_checks"]
        if self.plan.profile is None:
            checks.append({"t": time.time(), "profile": None, "ok": None, "detail": "skipped: unsandboxed plan"})
            self.save()
            return
        output = self.run_dir / f"seat-check-{len(checks) + 1}.txt"
        argv = [sys.executable, "-B", str(PLAYTEST), "--check-seat", "--sandbox-profile", str(self.plan.profile),
                "--seat-scripts", str(self.plan.scripts)]
        argv += [arg for probe in self.plan.deny_probes for arg in ("--deny-probe", probe)]
        done = subprocess.run(argv, capture_output=True, text=True, timeout=600, check=False)
        output.write_text(done.stdout + done.stderr)
        checks.append({"t": time.time(), "profile": str(self.plan.profile), "ok": done.returncode == 0,
                       "file": output.name})
        self.save()
        expect(done.returncode == 0, f"seat check failed under {self.plan.profile}; see {output}")

    def playtest_argv(self, cell: Cell, play: Path) -> list[str]:
        plan = self.plan
        argv = [sys.executable, "-B", str(PLAYTEST), "--task", str(cell.task), "--out", str(play),
                "--seats", ",".join(cell.seats), "--max-parallel", str(cell.max_parallel),
                "--seat-scripts", str(plan.scripts)]
        for seat, name in cell.seats.items():
            label = plan.labels[name]
            template = (label.template.replace("{scripts}", shlex.quote(str(plan.scripts)))
                        .replace("{model}", shlex.quote(label.model)))
            argv += ["--seat-cmd", f"{seat}={template}", "--model-label", f"{seat}={label.model}"]
        if plan.profile is not None:
            argv += ["--sandbox-profile", str(plan.profile)]
        if plan.pass_env:
            argv += ["--pass-env", ",".join(plan.pass_env)]
        for key, flag in (("timeout_sec", "--timeout-sec"), ("seat_timeout_sec", "--seat-timeout"),
                          ("stall_sec", "--stall-sec"), ("grace_sec", "--grace-sec")):
            if key in plan.timeouts:
                argv += [flag, str(plan.timeouts[key])]
        return argv

    def start(self, cell: Cell) -> None:
        expect(task_digest(cell.task) == self.state["task_digests"][cell.rel], f"task {cell.rel} changed during the wave")
        record = self.state["cells"][cell.id]
        number = len(record["attempts"]) + 1
        attempt_dir = self.run_dir / "cells" / cell.id / f"attempt-{number}"
        attempt_dir.mkdir(parents=True)
        argv = self.playtest_argv(cell, attempt_dir / "play")
        (attempt_dir / "command.json").write_text(json.dumps(argv, indent=2) + "\n")
        # The shell records playtest's exit code itself, so that the record survives a runner killed with -9.
        script = 'trap "" HUP; "$@"; code=$?; printf "%s\\n" "$code" > exit_code.tmp && mv exit_code.tmp exit_code'
        with (attempt_dir / "playtest.log").open("wb") as output:
            process = subprocess.Popen(["/bin/sh", "-c", script, "live-wave-attempt", *argv], cwd=attempt_dir,
                                       stdin=subprocess.DEVNULL, stdout=output, stderr=subprocess.STDOUT,
                                       start_new_session=True)
        record["attempts"].append({"n": number, "dir": str(attempt_dir.relative_to(self.run_dir)), "pid": process.pid,
                                   "started": time.time(), "ended": None, "exit_code": None, "outcome": None,
                                   "reasons": []})
        record["status"] = "running"
        self.jobs[cell.id] = Job(cell, attempt_dir, process.pid, process)
        self.save()
        self.log("start", cell=cell.id, attempt=number, reserve=cell.reserve)

    def exit_code(self, job: Job) -> tuple[bool, int | None]:
        """(ended, exit code); the code is None when the wrapper ended without recording one."""
        marker = job.attempt_dir / "exit_code"
        if job.process is not None:
            ended = job.process.poll() is not None
        else:
            ended = not alive(job.pid, job.attempt_dir)
        if marker.is_file():  # read after the liveness check: the wrapper writes it just before it exits
            if job.process is not None:
                job.process.wait()
            return True, int(marker.read_text().strip())
        return ended, None

    def finish(self, job: Job, code: int | None, interrupted: bool) -> None:
        cell = job.cell
        record = self.state["cells"][cell.id]
        attempt = record["attempts"][-1]
        attempt.update(ended=time.time(), exit_code=code, pid=None)
        evidence = None
        if interrupted and not (code in (0, 1) and (job.attempt_dir / "play" / "result.json").is_file()):
            attempt.update(outcome="interrupted", reasons=["the runner stopped or lost this playtest"])
            record["status"] = "pending"
        else:
            reasons, evidence = (["the playtest wrapper ended without an exit code"], None) if code is None else \
                classify(self.plan, cell, job.attempt_dir, code)
            attempt.update(outcome="infra" if reasons else "played", reasons=reasons)
            if reasons:
                record["infra"] += 1
                self.state["infra_streak"] += 1
                record["status"] = "infra_failed" if record["infra"] >= 2 else "pending"
                if self.state["infra_streak"] >= self.plan.max_infra_streak and not self.state["stopped"]:
                    self.state["stopped"] = f"{self.state['infra_streak']} infrastructure failures in a row"
                    self.stop_code = 3
            else:
                self.state["infra_streak"] = 0
                record["status"] = "done"
        del self.jobs[cell.id]
        if record["status"] in FINAL:
            self.write_record(cell, evidence)
        self.save()
        self.log("end", cell=cell.id, attempt=attempt["n"], outcome=attempt["outcome"], status=record["status"])

    def write_record(self, cell: Cell, evidence: dict | None) -> None:
        record = self.state["cells"][cell.id]
        entry = cell.entry
        played = next((a for a in reversed(record["attempts"]) if a["outcome"] == "played"), None)
        data = {"cell": cell.id, "index": cell.index, "arm": cell.arm, "model": self.plan.model(cell),
                "seat_labels": cell.seats, "task": cell.rel, "family": entry.get("family"),
                "variant": entry.get("variant", ""), "condition": entry.get("condition"),
                "instance": entry.get("instance"), "build_label": entry.get("label"), "status": record["status"],
                "difficulty": (entry.get("build") or {}).get("difficulty"),
                "build_seed": (entry.get("build") or {}).get("seed"),
                "attempt": played["dir"] if played else None,
                "attempts": [{key: a[key] for key in ("n", "dir", "outcome", "reasons", "exit_code")}
                             for a in record["attempts"]]}
        if played is not None:
            data |= evidence or {}
        else:
            data |= {"reward": None, "valid": False, "invalid_reason": "infrastructure failure (2 attempts)",
                     "measures": {}, "notes": [], "seats": {}, "failed_attempt": evidence}
        write_json(self.run_dir / "cells" / cell.id / "record.json", data)

    def recover(self) -> None:
        """After a restart: harvest playtests that ended, adopt ones that still run, mark the rest interrupted."""
        self.state["resumes"] += 1
        self.state["infra_streak"], self.state["stopped"] = 0, None
        by_id = {cell.id: cell for cell in self.plan.cells}
        for cell_id, record in self.state["cells"].items():
            if record["status"] != "running":
                continue
            attempt = record["attempts"][-1]
            job = Job(by_id[cell_id], self.run_dir / attempt["dir"], attempt["pid"], None)
            self.jobs[cell_id] = job
            ended, code = self.exit_code(job)
            if ended:
                self.finish(job, code, interrupted=code is None)
            else:
                self.log("adopt", cell=cell_id, attempt=attempt["n"], pid=job.pid)
        self.save()

    def next_cells(self) -> list[Cell]:
        """Cells to start now: strictly in plan order, stopping at the first one that does not fit."""
        chosen, planned = [], self.in_use()
        for cell in self.plan.cells:
            status = self.state["cells"][cell.id]["status"]
            if status in FINAL or status == "running":
                continue
            if not all(planned.get(k, 0) + n <= self.plan.caps.get(k, self.plan.caps["total"])
                       for k, n in cell.reserve.items()):
                break
            chosen.append(cell)
            for key, need in cell.reserve.items():
                planned[key] = planned.get(key, 0) + need
        return chosen

    def interrupt(self) -> None:
        for job in self.jobs.values():
            with contextlib.suppress(ProcessLookupError, PermissionError):
                os.killpg(job.pid, signal.SIGINT)  # playtest stops its seats and world on KeyboardInterrupt
        deadline = time.monotonic() + STOP_GRACE_SEC
        while time.monotonic() < deadline and not all(self.exit_code(job)[0] for job in self.jobs.values()):
            time.sleep(POLL_SEC)
        for job in list(self.jobs.values()):
            ended, code = self.exit_code(job)
            if not ended:
                with contextlib.suppress(ProcessLookupError, PermissionError):
                    os.killpg(job.pid, signal.SIGKILL)
                if job.process is not None:
                    job.process.wait()
            self.finish(job, code, interrupted=True)

    def run(self) -> int:
        self.recover()
        while True:
            for job in list(self.jobs.values()):
                ended, code = self.exit_code(job)
                if ended:
                    self.finish(job, code, interrupted=job.process is None and code is None)
            if self.signal_received is not None:
                self.log("stop", signal=self.signal_received)
                self.interrupt()
                return 130
            if not self.state["stopped"] and not self.drain_requested():
                try:
                    for cell in self.next_cells():
                        self.start(cell)
                except PlanError as exc:
                    self.state["stopped"], self.stop_code = str(exc), 2
                    self.save()
            if not self.jobs:
                break
            time.sleep(POLL_SEC)
        if self.state["stopped"]:
            self.log("stopped", reason=self.state["stopped"])
            return self.stop_code
        left = [cell_id for cell_id, record in self.state["cells"].items() if record["status"] not in FINAL]
        if self.draining:
            self.log("drained", not_started=left)
        return DRAINED if self.draining and left else 0

    def drain_requested(self) -> bool:
        """True from the first poll at which the stop file exists: no new cell starts, running ones finish."""
        if not self.draining and self.stop_file is not None and self.stop_file.exists():
            self.draining = True
            self.log("drain", stop_file=str(self.stop_file), running=sorted(self.jobs))
        return self.draining


def describe(plan: Plan) -> list[str]:
    lines = [f"plan {plan.path} (sha256 {plan.sha256[:12]}); manifest sha256 {plan.manifest_sha256}",
             f"caps {json.dumps(plan.caps, sort_keys=True)}; sandbox profile {plan.profile or 'NONE (unsandboxed)'}"]
    for cell in plan.cells:
        seats = ", ".join(f"{seat}={label}" for seat, label in cell.seats.items())
        lines.append(f"{cell.id}: {cell.rel} arm={cell.arm} [{seats}] reserve={json.dumps(cell.reserve, sort_keys=True)}")
    return lines


def command_run(args: argparse.Namespace) -> int:
    try:
        import yaml  # noqa: F401  (playtest.py needs it; fail here, before any seat starts)
    except ImportError:
        print("live_wave: PyYAML is required; run it with uvx --python 3.12 --with pyyaml", file=sys.stderr)
        return 2
    try:
        plan = load_plan(args.plan)
        digests = verify_bundle(plan)
        if args.dry_run:
            print("\n".join(describe(plan)))
            return 0
        args.run_dir.mkdir(parents=True, exist_ok=True)
        run_dir = args.run_dir.resolve()
        with (run_dir / ".lock").open("w") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                raise PlanError(f"another runner holds {run_dir}") from exc
            wave = Wave(plan, run_dir, stop_file=args.stop_file.resolve() if args.stop_file else None)
            wave.open(digests)
            wave.check_seat()

            def stop(signum: int, _frame: Any) -> None:
                wave.signal_received = signum

            signal.signal(signal.SIGINT, stop)
            signal.signal(signal.SIGTERM, stop)
            code = wave.run()
    except KeyboardInterrupt:
        print("live_wave: interrupted before play", file=sys.stderr)
        return 130
    except (PlanError, OSError) as exc:
        print(f"live_wave: {exc}", file=sys.stderr)
        return 2
    statuses = [cell["status"] for cell in wave.state["cells"].values()]
    print(f"live_wave: {statuses.count('done')} done, {statuses.count('infra_failed')} infra_failed, "
          f"{len(statuses) - statuses.count('done') - statuses.count('infra_failed')} open; state {wave.state_path}")
    if wave.state["stopped"]:
        print(f"live_wave: stopped: {wave.state['stopped']}", file=sys.stderr)
    elif wave.draining:
        print(f"live_wave: drained: {wave.stop_file} exists, so no new cell started; remove it and rerun to resume",
              file=sys.stderr)
    return code


def mcnemar_exact(b: int, c: int) -> float:
    """Two-sided exact McNemar: binomial(n = b + c, 1/2) on the discordant pairs; 1.0 when there are none."""
    assert b >= 0 and c >= 0
    n = b + c
    tail = sum(comb(n, i) for i in range(min(b, c) + 1))
    return float(min(Fraction(1), Fraction(2 * tail, 2**n)))


def fisher_exact(a: int, b: int, c: int, d: int) -> float:
    """Two-sided Fisher exact test on [[a, b], [c, d]]: every table with the same margins that is no more likely."""
    assert min(a, b, c, d) >= 0
    row1, row2, col1 = a + b, c + d, a + c
    weights = {x: comb(row1, x) * comb(row2, col1 - x) for x in range(max(0, col1 - row2), min(row1, col1) + 1)}
    observed = weights[a]
    return float(Fraction(sum(w for w in weights.values() if w <= observed), comb(row1 + row2, col1)))


def load_records(run_dir: Path) -> tuple[dict, list[dict]]:
    state = json.loads((run_dir / STATE).read_text())
    plan = json.loads((run_dir / "plan.json").read_text()) if (run_dir / "plan.json").is_file() else {}
    rows = []
    for cell_id in state["order"]:
        path = run_dir / "cells" / cell_id / "record.json"
        if path.is_file():
            rows.append(json.loads(path.read_text()))
        else:
            rows.append({"cell": cell_id, "status": state["cells"][cell_id]["status"], "valid": False,
                         "reward": None, "arm": None, "model": None})
    return {"state": state, "plan": plan}, rows


def build_tag(seed: Any) -> str | None:
    """A short salted hash of a build seed: equal for equal seeds, so pairs still form. The seed stays private, since
    a 10-hex tag fits about 2**13 of the 2**53 possible seeds."""
    if seed is None:
        return None
    return hashlib.sha256(f"{BUILD_TAG_SALT}:{seed}".encode()).hexdigest()[:BUILD_TAG_HEX]


def load_runs(run_dirs: list[Path]) -> list[dict]:
    """The rows of one or several run folders; with several, each cell id gets its folder's name as a prefix."""
    expect(bool(run_dirs), "no run folder")
    names = [run_dir.name for run_dir in run_dirs]
    names = names if len(set(names)) == len(names) else [str(run_dir) for run_dir in run_dirs]
    rows, seen = [], {}
    for run_dir, name in zip(run_dirs, names, strict=True):
        meta, records = load_records(run_dir)
        plan_id = meta["state"].get("plan_sha256") or str(run_dir)
        for row in records:
            key = (plan_id, row["cell"])
            if key in seen:
                raise PlanError(f"cell {row['cell']} of plan {plan_id[:12]} is in both {seen[key]} and {run_dir}")
            seen[key] = run_dir
            if len(run_dirs) > 1:
                row["cell"], row["run"] = f"{name}/{row['cell']}", name
            row["build"] = build_tag(row.pop("build_seed", None))
        rows += records
    return rows


def counted(row: dict) -> bool:
    return row.get("status") == "done" and bool(row.get("valid")) and row.get("reward") is not None


def build_report(run_dirs: list[Path], pair: tuple[str, str] | None, threshold: float) -> dict:
    rows = load_runs(run_dirs)
    for row in rows:
        row["win"] = row["reward"] >= threshold if counted(row) else None
    models = list(dict.fromkeys(row["model"] for row in rows if row.get("model")))
    arms = list(dict.fromkeys(row["arm"] for row in rows if row.get("arm")))
    wins = []
    for model, arm in itertools.product(models, arms):
        group = [row for row in rows if row.get("model") == model and row.get("arm") == arm]
        if group:
            valid = [row for row in group if counted(row)]
            wins.append({"model": model, "arm": arm, "wins": sum(row["win"] for row in valid), "n": len(valid),
                         "excluded": len(group) - len(valid)})
    table = {(w["model"], w["arm"]): w for w in wins}

    def fisher(kind: str, fixed: str, first: dict, second: dict) -> dict:
        p = fisher_exact(first["wins"], first["n"] - first["wins"], second["wins"], second["n"] - second["wins"])
        return {"kind": kind, "fixed": fixed, "a": first, "b": second, "p": p}

    tests = [fisher("models", arm, table[(m1, arm)], table[(m2, arm)]) for arm in arms
             for m1, m2 in itertools.combinations(models, 2) if (m1, arm) in table and (m2, arm) in table]
    report = {"run_dirs": [str(run_dir) for run_dir in run_dirs], "win_threshold": threshold, "cells": rows,
              "wins": wins, "fisher": tests,
              "unfinished": sum(row.get("status") not in FINAL for row in rows)}
    if pair is not None:
        report["fisher"] += [fisher("arms", model, table[(model, pair[0])], table[(model, pair[1])])
                             for model in models if (model, pair[0]) in table and (model, pair[1]) in table]
        report["paired"] = paired(rows, models, pair)
    return report


def paired(rows: list[dict], models: list[str], pair: tuple[str, str]) -> dict:
    """Per model, the k-th valid play of an instance in arm A against the k-th valid play of it in arm B. An instance
    is (family, variant, difficulty, build tag, number): the same number from another build is another instance."""
    pairs, summary = [], []
    for model in models:
        by_arm: dict[str, dict[tuple, list[dict]]] = {pair[0]: {}, pair[1]: {}}
        for row in rows:
            if row.get("model") == model and row.get("arm") in by_arm and counted(row):
                key = (row.get("family"), row.get("variant") or "", row.get("difficulty"), row.get("build"),
                       row.get("instance"))
                by_arm[row["arm"]].setdefault(key, []).append(row)
        counts = {"both": 0, "a_only": 0, "b_only": 0, "neither": 0}
        unpaired = 0
        for key in sorted(set(by_arm[pair[0]]) | set(by_arm[pair[1]]), key=str):
            first, second = by_arm[pair[0]].get(key, []), by_arm[pair[1]].get(key, [])
            unpaired += abs(len(first) - len(second))
            for k, (a, b) in enumerate(zip(first, second, strict=False)):
                outcome = ("both" if a["win"] and b["win"] else "a_only" if a["win"]
                           else "b_only" if b["win"] else "neither")
                counts[outcome] += 1
                pairs.append({"model": model, "family": key[0], "variant": key[1], "instance": key[4], "replicate": k,
                              "difficulty": key[2], "build": key[3],
                              "a_cell": a["cell"], "a_reward": a["reward"], "a_win": a["win"],
                              "b_cell": b["cell"], "b_reward": b["reward"], "b_win": b["win"], "outcome": outcome})
        n = sum(counts.values())
        if by_arm[pair[0]] and by_arm[pair[1]]:
            summary.append({"model": model, "n_pairs": n, **counts, "discordant": counts["a_only"] + counts["b_only"],
                            "unpaired": unpaired, "p_mcnemar": mcnemar_exact(counts["a_only"], counts["b_only"])})
    return {"arms": list(pair), "rows": pairs, "summary": summary}


def fmt(value: Any) -> str:
    if value is None:
        return "-"
    if isinstance(value, float):
        return f"{value:.4g}"
    return str(value)


def seat_text(seats: dict) -> str:
    parts = []
    for seat, info in seats.items():
        if info.get("mode") != "external":
            continue
        model = info.get("model_reported") or f"{info.get('model_label')} (label)"
        parts.append(f"{seat} {model} {fmt(info.get('seconds') and round(info['seconds']))}s "
                     f"{fmt(info.get('world_calls'))} calls exit {fmt(info.get('exit_code'))}")
    return "; ".join(parts) or "-"


def render_markdown(report: dict) -> str:
    lines = [f"# Live wave report: {', '.join(report['run_dirs'])}", "",
             f"A win is a valid reward >= {report['win_threshold']}. Infrastructure failures, invalid scores and "
             f"unfinished cells are excluded from n and counted. Unfinished cells: {report['unfinished']}.", "",
             "## Wins per model and arm", "", "| Model | Arm | Wins / n | Excluded |", "|---|---|---|---|"]
    lines += [f"| {w['model']} | {w['arm']} | {w['wins']} / {w['n']} | {w['excluded']} |" for w in report["wins"]]
    if report["fisher"]:
        lines += ["", "## Fisher exact tests (unpaired, two-sided)", "",
                  "| Compare | Within | A | B | p |", "|---|---|---|---|---|"]
        for test in report["fisher"]:
            a, b = test["a"], test["b"]
            names = (a["model"], b["model"]) if test["kind"] == "models" else (a["arm"], b["arm"])
            lines.append(f"| {test['kind']} | {test['fixed']} | {names[0]} {a['wins']}/{a['n']} | "
                         f"{names[1]} {b['wins']}/{b['n']} | {fmt(test['p'])} |")
    if "paired" in report:
        first, second = report["paired"]["arms"]
        lines += ["", f"## Paired: {first} (A) vs {second} (B), exact McNemar", "",
                  "| Model | Pairs | Both win | A only | B only | Neither | Unpaired plays | p |",
                  "|---|---|---|---|---|---|---|---|"]
        lines += [f"| {s['model']} | {s['n_pairs']} | {s['both']} | {s['a_only']} | {s['b_only']} | {s['neither']} | "
                  f"{s['unpaired']} | {fmt(s['p_mcnemar'])} |" for s in report["paired"]["summary"]]
        lines += ["", "| Model | Instance | A cell | A reward | B cell | B reward | Outcome |",
                  "|---|---|---|---|---|---|---|"]
        for p in report["paired"]["rows"]:
            instance = f"{p['family']}{'/' + p['variant'] if p['variant'] else ''} #{p['instance']}"
            instance += f" r{p['replicate']}" if p["replicate"] else ""
            lines.append(f"| {p['model']} | {instance} | {p['a_cell']} | {fmt(p['a_reward'])} | "
                         f"{p['b_cell']} | {fmt(p['b_reward'])} | {p['outcome']} |")
    lines += ["", "## Cells (plan order)", "",
              "| Cell | Arm | Model | Task | Status | Attempts | Reward | Win | Seats | Notes | Outside paths |",
              "|---|---|---|---|---|---|---|---|---|---|---|"]
    for row in report["cells"]:
        attempts = ", ".join(a["outcome"] for a in row.get("attempts", [])) or "-"
        outside = sum(len(s.get("outside_paths") or []) + len(s.get("host_paths") or [])
                      for s in row.get("seats", {}).values())
        task = f"{row.get('family')}/{row.get('condition')} #{row.get('instance')}" if row.get("family") else "-"
        status = row["status"] if row.get("valid") or row["status"] != "done" else f"invalid: {row.get('invalid_reason')}"
        lines.append(f"| {row['cell']} | {fmt(row.get('arm'))} | {fmt(row.get('model'))} | {task} | {status} | "
                     f"{attempts} | {fmt(row.get('reward'))} | {fmt(row.get('win'))} | "
                     f"{seat_text(row.get('seats', {}))} | {len(row.get('notes', []))} | {outside} |")
    noted = [row for row in report["cells"] if row.get("notes")]
    if noted:
        lines += ["", "## Crossing notes (verbatim)"]
        for row in noted:
            lines += ["", f"### {row['cell']} ({row.get('model')}, {row.get('arm')}, reward {fmt(row.get('reward'))})"]
            for note in row["notes"]:
                shift = f", shift {note['shift']}" if note.get("shift") is not None else ""
                lines += ["", f"{note['seat']} ({note['kind']}{shift}):", "",
                          *[f"> {line}" for line in str(note["text"]).splitlines() or [""]]]
    flagged = [(row["cell"], seat, info) for row in report["cells"] for seat, info in row.get("seats", {}).items()
               if info.get("outside_paths") or info.get("host_paths")]
    if flagged:
        lines += ["", "## Containment scan", "",
                  "Outside paths in parsed tool calls (playtest audit) and host paths anywhere in the seat log. "
                  "Named or shown, not proof of a read.", ""]
        for cell, seat, info in flagged:
            audit = "not audited" if info.get("outside_paths") is None else ", ".join(info["outside_paths"]) or "none"
            lines.append(f"- {cell} {seat}: tool calls: {audit}; log: {', '.join(info.get('host_paths') or []) or 'none'}")
    return "\n".join(lines) + "\n"


def command_report(args: argparse.Namespace) -> int:
    run_dirs = [run_dir.resolve() for run_dir in args.run_dirs]
    missing = [str(run_dir) for run_dir in run_dirs if not (run_dir / STATE).is_file()]
    if missing:
        print(f"live_wave: no {STATE} in {', '.join(missing)}", file=sys.stderr)
        return 2
    if len(run_dirs) > 1 and args.out is None:
        print("live_wave: a report of several run folders needs --out", file=sys.stderr)
        return 2
    try:
        report = build_report(run_dirs, tuple(args.pair) if args.pair else None, args.win_threshold)
    except PlanError as exc:
        print(f"live_wave: {exc}", file=sys.stderr)
        return 2
    out = (args.out or run_dirs[0]).resolve()
    out.mkdir(parents=True, exist_ok=True)
    write_json(out / "report.json", report)
    markdown = render_markdown(report)
    (out / "report.md").write_text(markdown)
    print(markdown, end="")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    run = commands.add_parser("run", help="play (or resume) every cell of a plan")
    run.add_argument("plan", type=Path)
    run.add_argument("--run-dir", type=Path, help="new folder, or the folder of the wave to resume")
    run.add_argument("--dry-run", action="store_true", help="check the plan and the bundle, list cells; play nothing")
    run.add_argument("--stop-file", type=Path, help="drain once this file exists: start no new cell, finish running ones")
    report = commands.add_parser("report", help="tables and exact tests from one or several run folders")
    report.add_argument("run_dirs", type=Path, nargs="+", metavar="RUN_DIR")
    report.add_argument("--pair", nargs=2, metavar=("ARM_A", "ARM_B"), help="pair two arms per model and instance")
    report.add_argument("--win-threshold", type=float, default=1.0, help="a valid reward at or above this is a win")
    report.add_argument("--out", type=Path, help="folder for report.json and report.md (default: the one run folder)")
    args = parser.parse_args(argv)
    if args.command == "run" and not args.dry_run and args.run_dir is None:
        parser.error("run needs --run-dir (or --dry-run)")
    return command_run(args) if args.command == "run" else command_report(args)


if __name__ == "__main__":
    raise SystemExit(main())
