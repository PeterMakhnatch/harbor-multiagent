import os
import socketserver
import threading
from contextlib import ExitStack
from pathlib import Path

from examples import native_evidence as e
from examples.seatlab.handoff_channel import aec_games as games, aec_session as session

ROOT = Path("/run/farama")
LOG = Path("/logs/world/episode.json")
SCENARIO = Path("/opt/farama/scenario.json")


class Handoff:
    def __init__(self, roles: tuple[str, str]):
        self.cv = threading.Condition()
        self.count = {r: 0 for r in roles}
        self.last: dict[str, tuple[int, int, str]] = {}
        self.active: tuple[str, int, bytes, list[int]] | None = None
        self.answer: tuple[int, str] | None = None
        self.status = "open"

    def choose(
        self, position: int, role: str, buf: bytes, choices: list[int]
    ) -> tuple[int, str]:
        with self.cv:
            if self.active is not None or self.status != "open":
                raise RuntimeError("native game requested overlapping turns")
            n = self.count[role]
            self.active = (role, n, buf, choices)
            self.answer = None
            self.cv.notify_all()
            if not self.cv.wait_for(lambda: self.answer is not None, timeout=300):
                raise TimeoutError(f"seat {role} did not submit turn {n}")
            assert self.answer is not None
            out = self.answer
            self.last[role] = (n, *out)
            self.count[role] = n + 1
            self.active = None
            self.answer = None
            self.cv.notify_all()
            return out

    def finish(self, status: str) -> None:
        with self.cv:
            self.status = status
            self.cv.notify_all()

    def request(self, role: str, obj: e.Record) -> e.Record:
        with self.cv:
            if obj == {"op": "observe"}:

                def ready() -> bool:
                    return self.status != "open" or (
                        self.active is not None
                        and self.active[0] == role
                        and self.answer is None
                    )

                if not self.cv.wait_for(ready, timeout=3):
                    return {"status": "waiting"}
                if self.status != "open":
                    return {"status": self.status}
                assert self.active is not None
                return {
                    "status": "your_turn",
                    "turn": self.active[1],
                    "prompt": self.active[2].decode("ascii"),
                }
            if (
                obj.keys() != {"op", "turn", "action", "input_sha256"}
                or obj["op"] != "act"
            ):
                raise ValueError("unknown role operation")
            n, action, ack = obj["turn"], obj["action"], obj["input_sha256"]
            if type(n) is not int or type(action) is not int or type(ack) is not str:
                raise ValueError("invalid action")
            receipt = (n, action, ack)
            if self.last.get(role) == receipt:
                return {"status": "accepted", "turn": n}
            if (
                self.status != "open"
                or self.active is None
                or self.active[:2] != (role, n)
            ):
                raise ValueError("not a current turn")
            _, _, wire, options = self.active
            if (
                action not in options
                or ack != games.digest(wire)
                or self.answer not in (None, (action, ack))
            ):
                raise ValueError("action does not match the issued turn")
            self.answer = (action, ack)
            self.cv.notify_all()
            return {"status": "accepted", "turn": n}


def endpoint(path: Path, role: str, world: Handoff) -> socketserver.UnixStreamServer:
    class Handler(socketserver.StreamRequestHandler):
        timeout = 8.0

        def handle(self) -> None:
            line = self.rfile.readline(8193)
            try:
                if len(line) > 8192 or not line.endswith(b"\n"):
                    raise ValueError("invalid request size")
                obj = e.strict_object(line, "role request")
                response = world.request(role, obj)
            except (e.Invalid, ValueError, TypeError, KeyError):
                response = {"status": "rejected"}
            try:
                self.wfile.write(games.wire(response) + b"\n")
            except (BrokenPipeError, ConnectionResetError):
                pass

    path.parent.mkdir(mode=0o755, parents=True, exist_ok=True)
    server = socketserver.UnixStreamServer(str(path), Handler)
    path.chmod(0o666)
    return server


def serve(scenario: e.Record, root: Path, log: Path) -> None:
    game, profile, seed = scenario["game"], scenario["profile"], scenario["seed"]
    games.configuration(game, profile, seed)
    roles = games.ROLES[game]
    world = Handoff(roles)
    with ExitStack() as stack:
        for role in roles:
            server = stack.enter_context(
                endpoint(root / role / "turn.sock", role, world)
            )
            threading.Thread(target=server.serve_forever, daemon=True).start()
            stack.callback(server.shutdown)
        try:
            data, _ = session.episode(game, profile, seed, world.choose)
            log.parent.mkdir(parents=True, exist_ok=True)
            temp = log.with_suffix(".writing")
            with temp.open("xb") as out:
                out.write(games.wire(data) + b"\n")
                out.flush()
                os.fsync(out.fileno())
            os.replace(temp, log)
            world.finish("closed")
        except BaseException:
            world.finish("unavailable")
            raise
        threading.Event().wait()


if __name__ == "__main__":
    serve(e.strict_object(SCENARIO.read_bytes(), "scenario"), ROOT, LOG)
