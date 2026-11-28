import hashlib
import json
import os
import subprocess
import tempfile
from pathlib import Path
from typing import Any

ENGINE_SHA256 = "f7b899a4038b95b14a824d5f8993984f79d73baa3254c385b6538327f9c0befd"
MAX_WORLDS = 4096
SOURCE = Path(__file__).with_name("SupplyLine.java").resolve()


def _request(row: tuple[int, int, int]) -> str:
    if type(row) is not tuple or len(row) != 3 or any(type(v) is not int for v in row):
        raise ValueError("expected (layout, lane, release_tick) integer tuple")
    layout, lane, tick = row
    if not (0 <= layout < 6 and -1 <= lane < 3 and 0 <= tick <= 180):
        raise ValueError("physical request outside the registered supply world")
    if lane == -1 and tick != 0:
        raise ValueError("idle has no release tick")
    return f"{layout} {lane} {tick}\n"


def _java_command(jar: Path) -> list[str]:
    home = os.environ.get("JAVA_HOME")
    java = str(Path(home).resolve() / "bin/java") if home else "java"
    args = [java, "-Xmx384m", "-Djava.awt.headless=true"]
    classes = os.environ.get("SUPPLY_CLASSES")
    if classes:
        directory = Path(classes).resolve(strict=True)
        if not (directory / "SupplyLine.class").is_file():
            raise RuntimeError(
                "SUPPLY_CLASSES does not contain the compiled native world"
            )
        return [*args, "-cp", os.pathsep.join((str(directory), str(jar))), "SupplyLine"]
    return [*args, "--class-path", str(jar), str(SOURCE)]


def _inventory(data: str) -> dict[str, Any]:
    result = json.loads(data)
    fields = {"deadline_tick", "end_tick", "at_deadline", "at_end"}
    if not isinstance(result, dict) or set(result) != fields:
        raise ValueError("native world returned unexpected inventory fields")
    for key, tick in (("deadline_tick", 180), ("end_tick", 360)):
        if type(result[key]) is not int or result[key] != tick:
            raise ValueError("native world sampled the wrong tick")
    for key in ("at_deadline", "at_end"):
        counts = result[key]
        if (
            not isinstance(counts, list)
            or len(counts) != 3
            or any(type(n) is not int or not 0 <= n < (1 << 31) for n in counts)
        ):
            raise ValueError("native world returned invalid inventory counts")
    if any(a > b for a, b in zip(result["at_deadline"], result["at_end"], strict=True)):
        raise ValueError("native receiving storage lost an item")
    return result


def run_batch(requests: list[tuple[int, int, int]]) -> list[dict[str, Any]]:
    if not isinstance(requests, list) or not 1 <= len(requests) <= MAX_WORLDS:
        raise ValueError(f"expected 1..{MAX_WORLDS} fresh supply worlds")
    payload = "".join(_request(row) for row in requests)
    jar = Path(os.environ.get("MINDUSTRY_JAR", "/opt/mindustry/server.jar")).resolve()
    with jar.open("rb") as stream:
        if hashlib.file_digest(stream, "sha256").hexdigest() != ENGINE_SHA256:
            raise ValueError("Mindustry JAR differs from the pinned v160.7 release")
    command = _java_command(jar)
    with tempfile.TemporaryDirectory(prefix="supply-world-") as home:
        env = {"PATH": os.environ.get("PATH", os.defpath), "HOME": home, "LC_ALL": "C"}
        command.insert(1, f"-Duser.home={home}")
        process = subprocess.run(
            command,
            input=payload,
            capture_output=True,
            text=True,
            encoding="utf-8",
            cwd=home,
            env=env,
            timeout=360,
            check=False,
        )
    if process.returncode:
        raise RuntimeError(
            f"Mindustry exited {process.returncode}: {process.stderr[-1600:]}"
        )
    lines = process.stdout.splitlines()
    if len(lines) != len(requests) or any(len(line) > 512 for line in lines):
        raise ValueError(
            "native world did not return exactly one inventory per request"
        )
    return [_inventory(line) for line in lines]
