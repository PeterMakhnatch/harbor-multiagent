import json
import os
import sys
import uuid
from pathlib import Path
from urllib.request import ProxyHandler, Request, build_opener

sys.path.insert(0, "/app")

from runtime import ENGINE_SHA256
from supply import score_request
from world import SCHEMA, reject_constant, unique_object

STATE = Path("/state/supply.json")
LOGS = Path("/logs/verifier")
KEYS = {
    "schema",
    "ticket",
    "run",
    "case",
    "engine_sha256",
    "request",
    "engine",
    "reward",
}


def freeze() -> None:
    request = Request(
        "http://127.0.0.1:8080/freeze",
        data=b"{}",
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with build_opener(ProxyHandler({})).open(request, timeout=100) as response:
        if json.loads(response.read(256)) != {"ok": True}:
            raise ValueError("world did not confirm native closure")


def evaluate(raw: bytes, case: int, ticket: str) -> int:
    seal = json.loads(
        raw, object_pairs_hook=unique_object, parse_constant=reject_constant
    )
    if type(seal) is not dict or seal.keys() != KEYS:
        raise ValueError("invalid native seal fields")
    if seal["schema"] != SCHEMA or seal["engine_sha256"] != ENGINE_SHA256:
        raise ValueError("unexpected native schema or engine")
    run = uuid.UUID(seal["run"])
    if str(run) != seal["run"] or run.version != 4:
        raise ValueError("invalid native run identity")
    if type(seal["case"]) is not int or seal["case"] != case:
        raise ValueError("native case mismatch")
    if seal["ticket"] != ticket:
        raise ValueError("native ticket mismatch")
    reward = score_request(case, seal["request"], seal["engine"])
    if type(seal["reward"]) is not int or seal["reward"] != reward:
        raise ValueError("native reward does not match the inventory")
    return reward


def publish(name: str, data: bytes) -> None:
    staged = LOGS / f".{name}.tmp"
    staged.write_bytes(data)
    staged.replace(LOGS / name)


def main() -> None:
    freeze()
    raw = STATE.read_bytes()
    if not 0 < len(raw) <= 4096:
        raise ValueError("invalid native seal size")
    reward = evaluate(
        raw,
        int(os.environ["SUPPLY_CASE"]),
        os.environ.get("SUPPLY_TICKET", "standalone"),
    )
    LOGS.mkdir(parents=True, exist_ok=True)
    publish("supply.json", raw)
    publish("reward.json", json.dumps({"reward": reward}).encode("ascii") + b"\n")
    print(f"reward={reward}")


if __name__ == "__main__":
    main()
