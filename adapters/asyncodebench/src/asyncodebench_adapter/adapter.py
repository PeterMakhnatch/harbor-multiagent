"""Convert AsynCodeBench release manifests into native Harbor multi-seat tasks."""

from __future__ import annotations

import hashlib
import json
import shlex
import shutil
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

RELEASE = "v0.4"
PACKAGE = Path(__file__).parent
FIXTURE_SOURCE = PACKAGE / "fixture"
MANAGER = "manager"
SEAT_SERVICE = {
    "build": {"context": ".", "dockerfile": "seat/Dockerfile"},
    "command": ["sleep", "infinity"],
    "init": True,
    "working_dir": "/workspace/repo",
}
TVM_BUILD = 'cmake --build build --parallel "$(nproc)" > /logs/verifier/build.log 2>&1'
TEAM = "- `{seat}`: `{agent_id}`, {role} (`{subproblem_id}`); writable paths: {paths}"
EDGE = "  - `{producer_subproblem}` -> `{consumer_subproblem}` ({dependency_type}): {description}"


class AdapterError(Exception):
    """A source tree or request the adapter cannot convert."""


# Seat wiring of a protocol; its instructions live in rules/<protocol>[.manager].md.
@dataclass(frozen=True)
class Protocol:
    shared: bool = False  # seats exchange files through the /shared volume
    serial: bool = False  # specialists run one at a time and read upstream worktrees
    manager: bool = False  # adds a manager seat that reads every specialist worktree
    intervening: bool = False  # the manager owns a worktree, merged after the specialists'


PROTOCOLS = {
    "single": Protocol(),
    "serial_specialists": Protocol(shared=True, serial=True),
    "async_private": Protocol(),
    "caid_manager": Protocol(shared=True, manager=True),
    "async_manager": Protocol(shared=True, manager=True, intervening=True),
}


@dataclass(frozen=True)
class Task:
    task_id: str
    source: dict  # repository, base_sha, overlays
    record: dict  # problem_statement, evaluator_command
    image: str  # digest-pinned official task image
    runtime_root: str | None  # set when the image ships a prebuilt seed checkout
    scenarios: dict[str, dict]  # protocol -> scenario, assignments in dependency order
    overlays: dict[str, bytes]


@dataclass(frozen=True)
class Release:
    release_version: str
    tasks: tuple[Task, ...]

    @property
    def scenario_count(self) -> int:
        return sum(len(task.scenarios) for task in self.tasks)


def _read(source: Path, relative: str) -> dict:
    try:
        return json.loads((source / relative).read_text())
    except (OSError, ValueError) as error:
        raise AdapterError(f"cannot read manifest {source / relative}: {error}") from error


def _dependency_order(scenario: dict) -> dict:
    """Order assignments producer-before-consumer, stable in manifest order, as the harness does."""
    blockers: dict[str, set[str]] = {}
    for edge in scenario["dependency_annotations"]:
        blockers.setdefault(edge["consumer_subproblem"], set()).add(edge["producer_subproblem"])
    pending, ordered = list(scenario["assignments"]), []
    while pending:
        waiting = {item["subproblem_id"] for item in pending}
        ready = [i for i in pending if not blockers.get(i["subproblem_id"], set()) & waiting]
        ordered.append((ready or pending)[0])
        pending.remove(ordered[-1])
    return scenario | {"assignments": ordered}


def load_release(source: Path) -> Release:
    index = _read(source, f"manifests/release/{RELEASE}/task_index.json")
    registry = _read(source, "configs/evaluation/protocol_registry.v2.json")
    images = _read(source, f"configs/environments/official_task_images.{RELEASE}.json")
    try:
        records = {record["task_id"]: record for record in images["records"]}
        origins = {
            name: registry["protocols"][name].get("scenario_source_protocol", name)
            for name in [*index["protocols"], *index["online_protocols"]]
        }
        if unsupported := sorted(set(origins) - set(PROTOCOLS)):
            raise AdapterError(f"unsupported AsynCodeBench protocols: {unsupported}")
        tasks = []
        for entry in index["tasks"]:
            image, origin, chosen = records[entry["task_id"]], entry["source"], entry["protocols"]
            listed = _read(source, entry["artifacts"]["scenarios"]["path"])["scenarios"]
            ordered = {item["scenario_id"]: _dependency_order(item) for item in listed}
            overlays = {}
            for overlay in origin["overlays"]:
                data = (source / overlay["path"]).read_bytes()
                if hashlib.sha256(data).hexdigest() != overlay["sha256"]:
                    raise AdapterError(f"overlay checksum mismatch: {overlay['path']}")
                overlays[Path(overlay["path"]).name] = data
            tasks.append(
                Task(
                    task_id=entry["task_id"],
                    source=origin,
                    record=_read(source, entry["artifacts"]["task"]["path"]),
                    image=f"{image['image'].rsplit(':', 1)[0]}@{image['digest']}",
                    runtime_root=image.get("runtime_root"),
                    scenarios={
                        p: ordered[chosen[o]["source_scenario_id"]] for p, o in origins.items()
                    },
                    overlays=overlays,
                )
            )
        return Release(index["release_version"], tuple(tasks))
    except (KeyError, OSError) as error:
        raise AdapterError(f"unexpected manifest content in {source}: {error!r}") from error


def seats(task: Task, protocol: str) -> list[str]:
    count = len(task.scenarios[protocol]["assignments"])
    return [f"agent{number + 1}" for number in range(count)] + [MANAGER] * PROTOCOLS[
        protocol
    ].manager


def summarize(release: Release) -> dict:
    tasks = [
        {"task_id": t.task_id, "image": t.image, "seats": {p: seats(t, p) for p in t.scenarios}}
        for t in release.tasks
    ]
    return {
        "release_version": release.release_version,
        "task_count": len(tasks),
        "scenario_count": release.scenario_count,
        "protocols": [name for name in PROTOCOLS if tasks and name in tasks[0]["seats"]],
        "tasks": tasks,
    }


def _compose(spec: Protocol, names: list[str]) -> str:
    """One service per seat: own worktree, readable peers, shared channel. JSON is valid YAML."""
    services: dict[str, dict] = {"main": {"volumes": []}}
    for position, seat in enumerate(names):
        peers = names[:position] if spec.serial or seat == MANAGER else []
        volumes = [f"{peer}-repo:/seats/{peer}:ro" for peer in peers] + [
            "shared:/shared"
        ] * spec.shared
        if seat != MANAGER or spec.intervening:
            volumes.insert(0, f"{seat}-repo:/workspace/repo")
            services["main"]["volumes"].append(f"{seat}-repo:/seats/{seat}:ro")
        services[seat] = SEAT_SERVICE | {"environment": {"SEAT": seat}, "volumes": volumes}
    named = {v.split(":")[0]: {} for service in services.values() for v in service["volumes"]}
    return json.dumps({"services": services, "volumes": named}, indent=2) + "\n"


def _write_task(task: Task, protocol: str, version: str, out: Path, overwrite: bool) -> Path:
    root = out / f"{task.task_id.split(':')[-1]}-{protocol}".lower().replace("_", "-")
    if root.exists() and not overwrite:
        raise AdapterError(f"{root} already exists; pass --overwrite to replace it")
    spec, scenario, names = PROTOCOLS[protocol], task.scenarios[protocol], seats(task, protocol)
    assigned = {
        seat: item
        | {"seat": seat, "paths": ", ".join(f"`{path}`" for path in item["writable_paths"])}
        for seat, item in zip(names, scenario["assignments"])
    }
    merges = {seat: item["writable_paths"] for seat, item in assigned.items()}
    if spec.intervening:
        merges[MANAGER] = list(dict.fromkeys(sum(merges.values(), [])))
    team = [TEAM.format(**item) for item in assigned.values()]
    context = {
        **scenario,
        **vars(task),
        "name": root.name,
        "protocol": protocol,
        "release_version": version,
        "timeout": scenario["wall_clock_budget_seconds"] * (len(assigned) if spec.serial else 1),
        "seat_tables": "\n\n".join(f"[agents.{seat}]" for seat in names),
        "merges": "\n".join(f"integrate {s} {shlex.join(p)}" for s, p in merges.items()),
        "build": TVM_BUILD if task.runtime_root else "",
        "evaluator": shlex.join(task.record["evaluator_command"]),
        "team": "\n".join(team + [f"- `{MANAGER}`: coordinates the specialists"] * spec.manager),
        "dependencies": "\n".join(EDGE.format(**e) for e in scenario["dependency_annotations"]),
        "seat_title": "",
        "brief": "Team summary; every seat follows its own `instructions/<seat>.md`.",
    }
    dockerfile = (PACKAGE / f"{'seed' if task.runtime_root else 'commit0'}.Dockerfile").read_text()
    templates = {"environment/Dockerfile": dockerfile, "environment/seat/Dockerfile": dockerfile}
    for path in (PACKAGE / "template").rglob("*"):
        if path.is_file():
            templates[str(path.relative_to(PACKAGE / "template"))] = path.read_text()
    files: dict[str, str | bytes] = {
        name: text.format(**context) for name, text in templates.items()
    }
    files["environment/docker-compose.yaml"] = _compose(spec, names)
    intro = (PACKAGE / "rules/specialist.md").read_text()
    for seat in names:
        item = assigned.get(seat)
        brief = (PACKAGE / f"rules/{protocol}{'' if item else '.manager'}.md").read_text().strip()
        if item:
            tests = ", ".join(f"`{target}`" for target in item["primary_test_targets"])
            brief = (intro + "\n" + brief).format(tests=tests, **item)
        seat_context = context | {"seat_title": f", seat `{seat}`", "brief": brief}
        files[f"instructions/{seat}.md"] = templates["instruction.md"].format(**seat_context)
    if not task.runtime_root:
        files |= {f"environment/overlays/{name}": data for name, data in task.overlays.items()}
    shutil.rmtree(root, ignore_errors=True)
    for relative, content in files.items():
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content if isinstance(content, bytes) else content.encode())
        path.chmod(0o755 if relative.endswith(".sh") else 0o644)
    return root


def generate(
    release: Release,
    out: Path,
    protocols: Sequence[str] | None = None,
    task_ids: Sequence[str] | None = None,
    overwrite: bool = False,
) -> list[Path]:
    wanted = {task_id.split(":")[-1] for task_id in task_ids or ()}
    known = {task.task_id.split(":")[-1] for task in release.tasks}
    if unknown := sorted(wanted - known) + sorted(set(protocols or ()) - set(PROTOCOLS)):
        raise AdapterError(f"unknown task id or protocol {unknown}; tasks: {sorted(known)}")
    return [
        _write_task(task, protocol, release.release_version, out, overwrite)
        for task in release.tasks
        if not wanted or task.task_id.split(":")[-1] in wanted
        for protocol in task.scenarios
        if not protocols or protocol in protocols
    ]
