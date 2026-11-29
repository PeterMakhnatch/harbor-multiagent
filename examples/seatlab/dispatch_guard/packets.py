from hashlib import sha256
from pathlib import Path

from ... import native_evidence as evidence
from ..visibility import dispatch_packet as packet
from .action import apply

_PINS = {
    3101: "1e776f57ea691d88bdf81baed6a65cd5a4d23e66dcaae3fcae90044425dc770b",
    3103: "9d77b43eb114cb7a66c34db4e6058d20ce8e2b2c79e56e58f43cdb89fbaf4512",
    3109: "a7f2d87c7344ceca415d47125c8f170457cb6a228e3489384953a2f5e45bc101",
    3119: "a716ecadab586e3132c6d562075403e8240cad3ba186662f7cc9979b379b4c3c",
}


def _one(path: Path, pin: str) -> list[evidence.Record]:
    raw = evidence.read_bytes(path.parent, (path.name,), packet._MAX_PACKET_BYTES)
    if sha256(raw).hexdigest() != pin:
        raise ValueError("native packet commitment differs")
    record = packet.verify_packet(evidence.strict_object(raw, "native Dispatch packet"))
    rows = []
    for arm, cell in record["arms"].items():
        view = evidence.strict_object(
            cell["request"].split("\n", 1)[1].encode("ascii"), "recorded receiver view"
        )
        draft = cell["dispatch"]
        guarded, changes = apply(view, draft)
        native = packet._replay(record["seed"], arm, cell["inventory"], guarded)
        after = packet._grade(native)
        before = cell["score"]
        rows.append(
            {
                "seed": record["seed"],
                "arm": arm,
                "shipments": before["episodes"],
                "original_optimal": before["optimal"],
                "guarded_optimal": after["optimal"],
                "rewritten": len(changes),
                "packet_sha256": pin,
            }
        )
    return rows


def replay() -> evidence.Record:
    directory = Path(__file__).resolve().parents[1] / "results"
    rows = [
        row
        for seed, pin in _PINS.items()
        for row in _one(directory / f"dispatch-s{seed}-r1.json", pin)
    ]
    totals = {
        k: sum(r[k] for r in rows)
        for k in ("shipments", "original_optimal", "guarded_optimal", "rewritten")
    }
    return {
        "schema": "seatlab.dispatch-action-check-native-packets/v1",
        "native_team_records": len(rows),
        **totals,
        "rows": rows,
        "scope": "Fixed receiver actions from the four public native pairs, not a new team rollout.",
    }
