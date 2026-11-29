import argparse
import hashlib
import json
import os
import sqlite3
import sys
from collections.abc import Callable
from contextlib import closing
from pathlib import Path
from uuid import UUID

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
from examples import native_evidence as e
from examples.seatlab.handoff_channel import waypoint_policy as policy
from examples.seatlab.visibility import seat_command


def cached(
    db: sqlite3.Connection, namespace: str, prompt: str, ask: Callable[[str], str]
) -> int:
    with db:
        db.execute("BEGIN IMMEDIATE")
        db.execute(
            "CREATE TABLE IF NOT EXISTS owner (id INTEGER PRIMARY KEY CHECK(id=1), identity TEXT NOT NULL)"
        )
        db.execute(
            "CREATE TABLE IF NOT EXISTS intents (prompt TEXT PRIMARY KEY, waypoint INTEGER CHECK (waypoint BETWEEN 0 AND 2))"
        )
        db.execute("INSERT OR IGNORE INTO owner VALUES(1,?)", (namespace,))
        e.require(
            db.execute("SELECT identity FROM owner WHERE id=1").fetchone()
            == (namespace,),
            "state belongs to another trial, role or model command",
        )
        row = db.execute(
            "SELECT waypoint FROM intents WHERE prompt=?", (prompt,)
        ).fetchone()
        if row is not None:
            e.require(
                row[0] is not None,
                "unsettled earlier request; refusing to call the backend twice",
            )
            return policy.index(row[0])
        e.require(
            db.execute("SELECT count(*) FROM intents").fetchone()[0] < 3,
            "more than three distinct waypoint inputs in this trial",
        )
        db.execute("INSERT INTO intents VALUES(?,NULL)", (prompt,))
    answer = e.strict_object(ask(prompt).encode(), "waypoint backend reply")
    e.require(answer.keys() == {"action"}, "expected one integer waypoint")
    chosen = policy.index(answer["action"])
    with db:
        changed = db.execute(
            "UPDATE intents SET waypoint=? WHERE prompt=? AND waypoint IS NULL",
            (chosen, prompt),
        )
        e.require(changed.rowcount == 1, "outstanding intent claim changed")
    return chosen


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(
        description="Native game seat. Ask a trusted command for a waypoint only when its role-private objective changes. Keep one fresh state file per trial and role."
    )
    p.add_argument("--role", choices=(policy.SPEAKER, policy.LISTENER), required=True)
    p.add_argument("--trial", type=UUID, required=True)
    p.add_argument("--state", type=Path, required=True)
    p.add_argument("--backend", type=Path, required=True)
    a = p.parse_args(argv)
    try:
        os.umask(0o077)
        config = e.read_bytes(a.backend.parent, (a.backend.name,), 65536)
        backend = seat_command._configured_seat(
            e.strict_object(config, "one backend command")
        )
        backend.require_executable()
        frame = e.strict_object(sys.stdin.buffer.read(16385), "seat transport")
        e.require(
            frame.keys() == {"schema", "prompt"}
            and frame["schema"] == "seatlab.seat-turn/v1"
            and type(frame["prompt"]) is str
            and 0 < len(frame["prompt"]) <= 8192,
            "invalid seat transport",
        )
        wire = frame["prompt"].encode("ascii")
        private = e.strict_object(wire, "private native seat view")
        e.require(private["seat"] == a.role, "wrong role for this state")
        namespace = json.dumps(
            [str(a.trial), a.role, policy.SCHEMA, hashlib.sha256(config).hexdigest()]
        )
        e.require(
            a.state.is_absolute() and not a.state.is_symlink(),
            "use an absolute, role-owned state file",
        )
        with closing(sqlite3.connect(a.state, timeout=3)) as db:
            action = policy.move(
                private, lambda prompt: cached(db, namespace, prompt, backend)
            )
        print(
            json.dumps(
                {
                    "text": json.dumps(
                        {
                            "action": action,
                            "input_sha256": "sha256:"
                            + hashlib.sha256(wire).hexdigest(),
                        },
                        separators=(",", ":"),
                    )
                }
            )
        )
        return 0
    except (
        OSError,
        sqlite3.Error,
        ValueError,
        KeyError,
        TypeError,
        TimeoutError,
    ) as err:
        print(str(err), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
