import hashlib
import json
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from examples import native_evidence as e
from examples.seatlab.handoff_channel import (
    aec_branch as br,
    aec_games as games,
    waypoint_panel as panel,
    waypoint_policy as policy,
    waypoint_seat as adapter,
    waypoint_transfer as transfer,
)


def listener(signal: int | None, x: float) -> e.Record:
    observation: e.Record = {
        "motion_and_landmarks": [0.0, 0.0, x, 0.0, 0.0, 2.0, 0.0, -2.0],
        "first_turn": signal is None,
    }
    if signal is not None:
        observation["delivered_symbol"] = signal
    return {
        "schema": "seatlab.aec-actor/v1",
        "game": "simple_speaker_listener_v4",
        "seat": "listener_0",
        "observation": observation,
        "legal_actions": [0, 1, 2, 3, 4],
    }


def test_waypoint_changes_motion_without_rebuying_same_private_intent(
    tmp_path: Path,
) -> None:
    issued = []
    state = tmp_path / "listener.sqlite"

    def ask(prompt: str) -> str:
        f = json.loads(prompt.splitlines()[-1])
        issued.append(f)
        assert f["observation"].keys() == {"delivered_symbol"} and set(f) == {
            "schema",
            "observation",
            "seat",
            "waypoints",
        }
        return json.dumps({"action": f["observation"]["delivered_symbol"]})

    def take(db: sqlite3.Connection, signal: int | None, x: float) -> int:
        return policy.move(
            listener(signal, x),
            lambda p: adapter.cached(db, "team A / listener", p, ask),
        )

    with closing(sqlite3.connect(state)) as d:
        assert take(d, None, 4) == 0 and take(d, 0, 4) == 2
    with closing(sqlite3.connect(state)) as d:
        assert (
            take(d, 0, -4) == 1
            and take(d, 1, -4) == 4
            and [v["observation"]["delivered_symbol"] for v in issued] == [0, 1]
        )
        with pytest.raises(e.Invalid, match="another trial"):
            policy.move(
                listener(0, 7), lambda p: adapter.cached(d, "team B / listener", p, ask)
            )
        assert len(issued) == 2
    leaked = listener(0, 4)
    leaked["observation"]["previous_reward"] = -1
    with pytest.raises(ValueError, match="message-only"):
        policy.move(leaked, lambda _: pytest.fail("should not pass reward to backend"))


def test_unknown_paid_reply_is_not_bought_again_after_restart(tmp_path: Path) -> None:
    issued = []
    state = tmp_path / "claims.sqlite"
    prompt = "private waypoint change"

    def disconnected(text: str) -> str:
        issued.append(text)
        raise TimeoutError("reply never arrived")

    with closing(sqlite3.connect(state)) as d, pytest.raises(TimeoutError):
        adapter.cached(d, "team B / speaker", prompt, disconnected)
    with (
        closing(sqlite3.connect(state)) as d,
        pytest.raises(e.Invalid, match="unsettled"),
    ):
        adapter.cached(d, "team B / speaker", prompt, disconnected)
    assert issued == [prompt]


def test_wrong_or_reused_native_team_cannot_prove_a_waypoint_gain(
    tmp_path: Path,
) -> None:
    pytest.importorskip("mpe2")
    root = Path(panel.__file__).parent / "fixtures" / "role-replication"
    sample = root / "waypoints.json"
    pin = "sha256:473b2b6813affcb57ade717a153e7ac283afa9fb570102c45e6c3c712902d31a"
    obj = br.load(sample, pin)
    k = "world-19424011"
    other = "world-19424012"
    obj["teams"][k]["native"] = obj["teams"][other]["native"]
    data = games.wire(obj) + b"\n"
    wrong = tmp_path / "wrong.json"
    wrong.write_bytes(data)
    with pytest.raises(e.Invalid, match="matched layout"):
        panel.verify(
            wrong, "sha256:" + hashlib.sha256(data).hexdigest(), root / "panel.json"
        )


def test_transfer_issues_no_grade_for_an_unseen_or_conflicting_model_input() -> None:
    pytest.importorskip("mpe2")
    source = br.load(transfer.FIXTURE, transfer.PIN)
    book = transfer.catalog(source)
    seed = source["teams"]["world-19424011"]["native"]["scenario"]["seed"]
    missing = transfer.layout(seed, {})
    assert missing["status"] == "unidentified" and "goal" not in missing
    assert missing["reason"] == "no prior model reply"
    for (role, _), votes in book.items():
        if role == missing["role"]:
            votes[(next(iter(votes)) + 1) % 3] += 1
    conflict = transfer.layout(seed, book)
    assert conflict["status"] == "unidentified" and "goal" not in conflict
    assert conflict["reason"] == "observed replies disagree"
    assert conflict["prompt_sha256"] == missing["prompt_sha256"]
