import math
from pathlib import Path

from examples import native_evidence as e
from examples.seatlab.handoff_channel import aec_games as games, aec_session as session


def score(scenario: e.Record, source: e.Record) -> e.Record:
    e.require(
        scenario.keys() == {"game", "profile", "seed"}
        and all(e.same(v, source.get(k)) for k, v in scenario.items()),
        "episode is not the assigned game, seed and interface",
    )
    record, _ = session.replay(source)
    roles = games.ROLES[record["game"]]
    last = next(
        row["native_rewards"]
        for row in reversed(record["turns"])
        if row["action"] is not None
    )
    if record["game"] == games.MPE:
        e.require(
            last[roles[0]] == last[roles[1]] <= 0, "stock cooperative reward differs"
        )
        result = 1.0 / (1.0 - last[roles[0]])
        metric = "1 / (1 - native terminal shared reward)"
    else:
        first, second = (record["returns"][r] for r in roles)
        e.require(
            first == -second and first in (-1.0, 0.0, 1.0),
            "invalid native board return",
        )
        result = (first + 1.0) / 2.0
        metric = "(native first-player return + 1) / 2"
    e.require(
        math.isfinite(result) and 0 <= result <= 1,
        "native result outside Harbor’s unit interval",
    )
    success = -last[roles[0]] <= 0.01 if record["game"] == games.MPE else None
    return {
        "schema": "seatlab.farama-harbor-grade/v1",
        "metric": metric,
        "reward": result,
        "within_target_radius": success,
        "native_terminal": last,
        "native_returns": record["returns"],
        "actions_by_seat": record["actions_by_seat"],
        "episode_sha256": games.digest(games.wire(source) + b"\n"),
    }


def main() -> None:
    scenario = e.strict_object(
        Path("/opt/farama/scenario.json").read_bytes(), "assigned world"
    )
    raw = e.read_bytes(Path("/logs/world"), ("episode.json",), 1 << 20)
    data = e.strict_object(raw, "complete world episode")
    proof = score(scenario, data)
    e.require(
        games.digest(raw) == proof["episode_sha256"],
        "episode is not its native canonical encoding",
    )
    root = Path("/logs/verifier")
    root.mkdir(parents=True, exist_ok=True)
    (root / "farama-grade.json").write_bytes(games.wire(proof) + b"\n")
    (root / "reward.txt").write_text(str(proof["reward"]) + "\n", encoding="ascii")


if __name__ == "__main__":
    main()
