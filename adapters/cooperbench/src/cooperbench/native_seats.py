"""Native Harbor multi-seat generation for CooperBench tasks.

The sidecar mode bakes an LLM harness into two sidecar containers and runs
Harbor with ``--agent nop``. Native-seats mode instead declares each CooperBench
agent as a Harbor seat (``[agents.agent1]`` / ``[agents.agent2]``), so any Harbor
harness and model can fill it through ``participants``.

Layout differences from sidecar mode:

- ``main`` only verifies (and, for the ``talk`` protocol, runs the Redis message
  broker under the ``redis`` network alias). It holds no harness and no API keys.
- Every seat runs ``seat_patch_sync`` as its container process. It mirrors the
  seat's workspace diff to ``/shared/<seat>/agent.patch`` on a volume shared with
  ``main``, so the verifier never depends on the agent handing a patch off.
- Every emitted git command passes ``-c core.hooksPath=/dev/null``.
"""

from __future__ import annotations

import re
import shutil
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .adapter import CooperBenchPair, HarborTaskPaths

MODES = ("sidecar", "native-seats")
PROTOCOLS = ("talk", "silent", "solo")
GIT = "git -c core.hooksPath=/dev/null"

_GIT_COMMAND = re.compile(
    r"\bgit (?=(?:add|apply|checkout|clean|commit|config|diff|merge|reset|rev-parse)\b)"
)

DOCKERIGNORE = "".join(
    f"{pattern}\n**/{pattern}\n"
    for pattern in (".git", ".env", ".env.*", "*.pem", "*.key", "__pycache__", ".venv")
)

_IMAGE_PRELUDE = """FROM {image_name}

# Override the pre-built image entrypoint (runner.sh) -- Harbor manages lifecycle
ENTRYPOINT []

# Keep language toolchains in PATH for login and non-login shells alike.
ENV PATH="/usr/local/go/bin:/go/bin:/usr/local/cargo/bin:/root/.cargo/bin:${PATH}"
RUN mkdir -p /etc/profile.d && \\
    printf '%s\\n' 'export PATH="/usr/local/go/bin:/go/bin:/usr/local/cargo/bin:/root/.cargo/bin:${PATH}"' \\
    > /etc/profile.d/toolchain-path.sh
"""

_MAIN_DOCKERFILE = (
    _IMAGE_PRELUDE
    + """{redis}
RUN mkdir -p /shared /logs/verifier /logs/agent /patches /tests

# Git identity for merge operations in the verifier
RUN {git} config --global user.email "eval@cooperbench.local" && \\
    {git} config --global user.name "CooperBench Eval"
"""
)
_MAIN_REDIS = """
# Message broker for the talk protocol
RUN apt-get update -qq && apt-get install -y -qq redis-server >/dev/null
"""

_SEAT_DOCKERFILE = (
    _IMAGE_PRELUDE
    + """
# Harbor installs the participant's harness at setup; no harness or key is baked in.
RUN apt-get update -qq && apt-get install -y -qq curl ca-certificates{packages} >/dev/null
{messaging}
COPY seat/seat_patch_sync /usr/local/bin/seat_patch_sync
RUN chmod +x /usr/local/bin/seat_patch_sync && mkdir -p /shared /logs/agent
"""
)
_SEAT_MESSAGING = """
COPY seat/send_message seat/check_messages /usr/local/bin/
RUN chmod +x /usr/local/bin/send_message /usr/local/bin/check_messages
"""

SEAT_PATCH_SYNC = f"""#!/bin/bash
# Mirrors this seat's workspace diff (against the starting commit, new files
# included) to /shared/$AGENT_ID/agent.patch. A private index keeps it off the
# agent's own staging area and index lock. The verifier asks for a final flush
# with collect.request; agent.done acknowledges a capture made after it.
OUT="/shared/${{AGENT_ID:?AGENT_ID is required}}"
INDEX=/tmp/seat_patch_sync.index
mkdir -p "$OUT"
cd /workspace/repo || exit 1
BASE_SHA=$({GIT} rev-parse HEAD) || exit 1

capture() {{
    cp "$({GIT} rev-parse --git-path index)" "$INDEX" 2>/dev/null || rm -f "$INDEX"
    GIT_INDEX_FILE="$INDEX" {GIT} add -A 2>/dev/null &&
        GIT_INDEX_FILE="$INDEX" {GIT} diff --cached --binary "$BASE_SHA" \\
            > "$OUT/agent.patch.tmp" 2>/dev/null &&
        mv -f "$OUT/agent.patch.tmp" "$OUT/agent.patch"
}}

while true; do
    requested=0
    [ -f "$OUT/collect.request" ] && requested=1
    capture
    [ "$requested" -eq 1 ] && echo done > "$OUT/agent.done"
    sleep 2
done
"""

_TEST_PRELUDE = """
# -------------------------------------------------------------------------
# Native seats: each seat mirrors its workspace diff to
# /shared/<seat>/agent.patch. Ask for a final flush (acknowledged with
# agent.done) and take the oracle's combined.patch from a seat that ran solve.sh.
# -------------------------------------------------------------------------
for seat in {seats}; do
    mkdir -p "/shared/$seat"
    touch "/shared/$seat/collect.request"
    if [ -f "/shared/$seat/combined.patch" ]; then
        cp "/shared/$seat/combined.patch" /patches/combined.patch
    fi
done

# Harbor reads only numeric rewards. On exit, keep the full record in
# details.json and reduce reward.json to its numeric fields.
_numeric_rewards() {
    python3 - <<'PY'
import json, pathlib
path = pathlib.Path("/logs/verifier/reward.json")
if path.is_file():
    record = json.loads(path.read_text())
    (path.parent / "details.json").write_text(json.dumps(record) + "\\n")
    numeric = {k: int(v) for k, v in record.items() if isinstance(v, (bool, int))}
    path.write_text(json.dumps(numeric) + "\\n")
PY
}
trap _numeric_rewards EXIT
"""
_TEST_SOLO = """
# Solo: agent1 implements both features, so agent2 contributes an empty patch.
mkdir -p /shared/agent2
: > /shared/agent2/agent.patch
touch /shared/agent2/agent.done
"""

_COLLABORATION = {
    "talk": (
        "Another agent, `{other}`, implements a different feature in its own copy of"
        " this repository at the same time. When you both stop, your two patches are"
        " merged and both features' hidden tests run on the merged result. A merge"
        " conflict fails both of you, so coordinate before you edit:\n\n"
        '- `send_message {other} "<text>"` sends `{other}` a message.\n'
        "- `check_messages` prints, and consumes, the messages sent to you.\n\n"
        "Tell `{other}` early which files and line ranges you will change, and check"
        " for messages before you edit and before you stop."
    ),
    "silent": (
        "Another agent, `{other}`, implements a different feature in its own copy of"
        " this repository at the same time. When you both stop, your two patches are"
        " merged and both features' hidden tests run on the merged result. A merge"
        " conflict fails both of you. There is no message channel: you cannot"
        " communicate with `{other}`, so keep your change small and local to the code"
        " your feature needs."
    ),
    "solo": (
        "You work alone: no other agent and no message channel. Implement both"
        " features in this one checkout; both features' hidden tests run on your"
        " patch."
    ),
}

_INSTRUCTION = """# CooperBench: {repo} task {task_id}

You are `{seat}`. The repository is checked out at `/workspace/repo`.

{features}

## Collaboration

{collaboration}

## Git hygiene

Never let repository hooks run. Put `-c core.hooksPath=/dev/null` right after
`git` in every command, for example:

    {git} status --short
    {git} diff

Changes to test files are dropped from your patch, so do not rely on them.

## Handoff

Your patch is the diff of `/workspace/repo` against the starting commit, new
files included. It is captured for you at `/shared/{seat}/agent.patch`; you do
not need to commit or write it yourself. It is what these commands print:

    {git} add -A
    {git} diff --cached <starting-commit>

Before you stop, leave every change you intend to submit in `/workspace/repo`
and remove build output and scratch files that are not part of your feature.
"""


def _replace_once(text: str, old: str, new: str, what: str) -> str:
    if text.count(old) != 1:
        raise ValueError(f"native-seats: expected exactly one {old!r} in {what}")
    return text.replace(old, new)


def _hook_safe(script: str) -> str:
    return _GIT_COMMAND.sub(f"{GIT} ", script)


def _task_toml(task_toml: str, seats: tuple[str, ...], protocol: str) -> str:
    out, versions = re.subn(
        r'(?m)^schema_version = "[^"]*"$', 'schema_version = "1.4"', task_toml
    )
    out, tables = re.subn(
        r"(?m)^\[metadata\]$",
        f'[metadata]\nmode = "native-seats"\nprotocol = "{protocol}"',
        out,
    )
    if versions != 1 or tables != 1:
        raise ValueError(
            "native-seats: task.toml template needs one schema_version and one"
            " [metadata] table"
        )
    return out.rstrip("\n") + "\n" + "".join(f"\n[agents.{seat}]\n" for seat in seats)


def _instruction(pair: CooperBenchPair, seat: str, protocol: str) -> str:
    features = {"agent1": pair.feature_a, "agent2": pair.feature_b}
    if protocol == "solo":
        body = "\n\n".join(
            f"## Feature {index}\n\n{feature.problem_statement.strip()}"
            for index, feature in enumerate(features.values(), start=1)
        )
    else:
        body = f"## Your feature\n\n{features[seat].problem_statement.strip()}"
    other = "agent2" if seat == "agent1" else "agent1"
    values = {
        "repo": pair.repo,
        "task_id": pair.task_id,
        "collaboration": _COLLABORATION[protocol].replace("{other}", other),
        "seat": seat,
        "git": GIT,
        "features": body,
    }
    out = _INSTRUCTION
    for key, value in values.items():
        out = out.replace("{" + key + "}", value)
    return out


def _compose(seats: tuple[str, ...], talk: bool) -> str:
    lines = ["services:", "  main:", "    volumes:"]
    lines += [f"      - {seat}_out:/shared/{seat}" for seat in seats]
    if talk:
        lines += [
            '    command: ["redis-server", "--bind", "0.0.0.0", "--protected-mode",'
            ' "no", "--save", "", "--dir", "/tmp"]',
            "    networks:",
            "      default:",
            "        aliases: [redis]",
            "    healthcheck:",
            '      test: ["CMD", "redis-cli", "ping"]',
            "      interval: 2s",
            "      timeout: 3s",
            "      retries: 15",
        ]
    for seat in seats:
        lines += [
            f"  {seat}:",
            "    build:",
            "      context: .",
            "      dockerfile: seat/Dockerfile",
            '    command: ["bash", "/usr/local/bin/seat_patch_sync"]',
            "    init: true",
            "    working_dir: /workspace/repo",
            "    environment:",
            f"      AGENT_ID: {seat}",
            "    volumes:",
            f"      - {seat}_out:/shared/{seat}",
        ]
        if talk:
            lines += [
                "    depends_on:",
                "      main:",
                "        condition: service_healthy",
            ]
    lines += ["volumes:"] + [f"  {seat}_out: {{}}" for seat in seats]
    return "\n".join(lines) + "\n"


def _test_sh(test_sh: str, seats: tuple[str, ...]) -> str:
    prelude = _TEST_PRELUDE.replace("{seats}", " ".join(seats))
    if "agent2" not in seats:
        prelude += _TEST_SOLO
    anchor = "mkdir -p /logs/verifier /patches\n"
    out = _replace_once(test_sh, anchor, anchor + prelude, "tests/test.sh")
    out = _replace_once(
        out,
        "${COOPERBENCH_SIDECAR_TIMEOUT:-1800}",
        "${COOPERBENCH_SEAT_FLUSH_TIMEOUT:-60}",
        "tests/test.sh",
    )
    return _hook_safe(out)


def _solve_sh(solve_sh: str) -> str:
    if "/patches" not in solve_sh:
        raise ValueError("native-seats: solution/solve.sh never writes to /patches")
    return _hook_safe(solve_sh.replace("/patches", '"/shared/${AGENT_ID}"'))


def write_native_seats_task(
    pair: CooperBenchPair,
    paths: HarborTaskPaths,
    *,
    template_dir: Path,
    image_name: str,
    protocol: str,
) -> None:
    """Turn a task directory that holds the rendered sidecar ``task.toml``,
    ``tests/`` and ``solution/`` into a native multi-seat task."""
    if protocol not in PROTOCOLS:
        raise ValueError(
            f"Unknown protocol: {protocol}. Choose from: {', '.join(PROTOCOLS)}"
        )
    seats = ("agent1",) if protocol == "solo" else ("agent1", "agent2")
    talk = protocol == "talk"
    seat_dir = paths.environment_dir / "seat"
    instructions_dir = paths.task_dir / "instructions"
    seat_dir.mkdir(parents=True, exist_ok=True)
    instructions_dir.mkdir(parents=True, exist_ok=True)

    for path, transform in (
        (paths.task_toml_path, lambda text: _task_toml(text, seats, protocol)),
        (paths.tests_dir / "test.sh", lambda text: _test_sh(text, seats)),
        (paths.solution_dir / "solve.sh", _solve_sh),
    ):
        path.write_text(transform(path.read_text(encoding="utf-8")), encoding="utf-8")

    paths.instruction_path.write_text(
        f"CooperBench cooperative task: {pair.repo} task {pair.task_id} (native"
        f" seats, {protocol} protocol). Each seat reads instructions/<seat>.md.\n",
        encoding="utf-8",
    )
    for seat in seats:
        (instructions_dir / f"{seat}.md").write_text(
            _instruction(pair, seat, protocol), encoding="utf-8"
        )

    files = {
        paths.environment_dir / ".dockerignore": DOCKERIGNORE,
        paths.environment_dir / "docker-compose.yaml": _compose(seats, talk),
        paths.environment_dir / "Dockerfile": _MAIN_DOCKERFILE.replace(
            "{redis}", _MAIN_REDIS if talk else ""
        ),
        seat_dir / "Dockerfile": _SEAT_DOCKERFILE.replace(
            "{packages}", " redis-tools" if talk else ""
        ).replace("{messaging}", _SEAT_MESSAGING if talk else ""),
        seat_dir / "seat_patch_sync": SEAT_PATCH_SYNC,
    }
    for path, content in files.items():
        path.write_text(
            content.replace("{image_name}", image_name).replace("{git}", GIT),
            encoding="utf-8",
        )
    (seat_dir / "seat_patch_sync").chmod(0o755)
    if talk:
        for name in ("send_message", "check_messages"):
            shutil.copy2(template_dir / "environment" / name, seat_dir / name)
            (seat_dir / name).chmod(0o755)
