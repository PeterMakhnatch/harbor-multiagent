import argparse
import hmac
import ipaddress
import json
import logging
import os
import re
import secrets
import threading
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, cast, override

from runtime import ENGINE_SHA256, run_batch
from supply import Round

type Record = dict[str, Any]

ROLES = ("orders", "routes")
SCHEMA = "mindustry.supply-run/v1"
TICKET = re.compile(r"ms-[0-9a-f]{24}")
MAX_BODY = 1024
OK = {"ok": True}
logger = logging.getLogger(__name__)


class Refusal(Exception):
    def __init__(self, status: int, reason: str) -> None:
        super().__init__(reason)
        self.status = status
        self.reason = reason


def unique_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("duplicate JSON key")
    return result


def reject_constant(name: str) -> object:
    raise ValueError(f"invalid JSON constant: {name}")


def encode(value: Record) -> bytes:
    return json.dumps(value, separators=(",", ":"), allow_nan=False).encode("utf-8")


def publish_tokens(root: Path, tokens: dict[str, str]) -> None:
    for role, token in tokens.items():
        directory = root / role
        directory.mkdir(mode=0o755, parents=True, exist_ok=True)
        staged = directory / f".token-{uuid.uuid4()}"
        staged.write_text(token, encoding="ascii")
        staged.chmod(0o444)
        os.replace(staged, directory / "token")


class World:
    def __init__(self, case: int, state_dir: Path, ticket: str) -> None:
        if ticket != "standalone" and not TICKET.fullmatch(ticket):
            raise ValueError("invalid supply registration ticket")
        self.ticket = ticket
        self.round = Round(case)
        self.case = case
        self.run = str(uuid.uuid4())
        self.tokens = {role: secrets.token_urlsafe(32) for role in ROLES}
        self.state_dir = state_dir
        self.state_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.state_dir.chmod(0o700)
        self.seal_path = self.state_dir / "supply.json"
        if self.seal_path.exists():
            raise FileExistsError("a native state seal already exists")
        self.lock = threading.Lock()
        self.closed = False
        self.fault = False

    def authenticate(self, values: list[str]) -> str:
        if len(values) == 1 and values[0].startswith("Bearer "):
            presented = values[0][7:].encode("utf-8")
            for role, token in self.tokens.items():
                if hmac.compare_digest(presented, token.encode("ascii")):
                    return role
        raise Refusal(401, "send Authorization: Bearer <token>")

    def handle(self, role: str, method: str, path: str, body: Record) -> Record:
        with self.lock:
            if self.fault:
                raise Refusal(503, "world unavailable")
            if self.closed:
                raise Refusal(409, "world closed")
            if (method, path) == ("GET", "/view"):
                return self.round.view(role)
            if (method, path) == ("POST", "/send") and role == "orders":
                if set(body) != {"message"} or type(body["message"]) is not str:
                    raise Refusal(400, "send one message string")
                try:
                    self.round.send(body["message"])
                except ValueError:
                    raise Refusal(
                        409, "message invalid or no longer accepted"
                    ) from None
                return OK
            if (method, path) == ("POST", "/route") and role == "routes":
                if set(body) != {"lane", "release_tick"} or any(
                    type(body[key]) is not int for key in body
                ):
                    raise Refusal(400, "send integer lane and release_tick")
                try:
                    self.round.route(body["lane"], body["release_tick"])
                except ValueError:
                    raise Refusal(409, "route invalid or no longer accepted") from None
                return OK
            raise Refusal(403, "not a role action")

    def write_seal(self, seal: Record) -> None:
        staged = self.state_dir / f".{self.run}.tmp"
        try:
            staged.write_bytes(encode(seal))
            staged.chmod(0o400)
            os.link(staged, self.seal_path)
        finally:
            staged.unlink(missing_ok=True)

    def freeze(self) -> Record:
        with self.lock:
            if self.fault:
                raise Refusal(503, "world unavailable")
            if self.closed:
                return OK
            self.closed = True
            try:
                request = self.round.request()
                (engine,) = run_batch([request])
                outcome = self.round.outcome(engine)
                reward = outcome["reward"]
                if type(reward) is not int or reward not in (0, 1):
                    raise ValueError("native reward is not binary")
                self.write_seal(
                    {
                        "schema": SCHEMA,
                        "run": self.run,
                        "ticket": self.ticket,
                        "case": self.case,
                        "engine_sha256": ENGINE_SHA256,
                        "request": list(request),
                        "engine": engine,
                        "reward": reward,
                    }
                )
            except Exception:
                self.fault = True
                logger.exception("native closure failed")
                raise Refusal(500, "native closure failed") from None
            return OK


class WorldServer(ThreadingHTTPServer):
    daemon_threads = True
    request_queue_size = 16

    def __init__(self, world: World, address: tuple[str, int]) -> None:
        self.world = world
        self.handlers = threading.BoundedSemaphore(16)
        super().__init__(address, Handler)

    @override
    def process_request(self, request, client_address) -> None:
        if not self.handlers.acquire(blocking=False):
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except BaseException:
            self.handlers.release()
            raise

    @override
    def process_request_thread(self, request, client_address) -> None:
        try:
            super().process_request_thread(request, client_address)
        finally:
            self.handlers.release()


class Handler(BaseHTTPRequestHandler):
    timeout = 5.0

    @override
    def log_message(self, format: str, *args) -> None:
        pass

    def reply(self, status: int, value: Record) -> None:
        data = encode(value)
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def body(self) -> Record:
        lengths = self.headers.get_all("Content-Length", [])
        if len(lengths) != 1 or self.headers.get("Transfer-Encoding") is not None:
            raise Refusal(411, "send one Content-Length and no Transfer-Encoding")
        length = lengths[0].strip()
        if not (length.isascii() and length.isdigit() and len(length) <= 5):
            raise Refusal(400, "invalid Content-Length")
        size = int(length)
        if not 1 <= size <= MAX_BODY:
            raise Refusal(413, "invalid body size")
        raw = self.rfile.read(size)
        if len(raw) != size:
            raise Refusal(400, "incomplete body")
        try:
            value = json.loads(
                raw, object_pairs_hook=unique_object, parse_constant=reject_constant
            )
        except (ValueError, RecursionError):
            raise Refusal(400, "invalid JSON") from None
        if type(value) is not dict:
            raise Refusal(400, "send a JSON object")
        return value

    def dispatch(self, method: str) -> Record:
        world = cast(WorldServer, self.server).world
        path = self.path
        if (method, path) == ("GET", "/health"):
            if world.fault:
                raise Refusal(503, "world unavailable")
            return OK
        if (method, path) == ("POST", "/freeze"):
            if not ipaddress.ip_address(self.client_address[0]).is_loopback:
                raise Refusal(403, "referee only")
            if self.body() != {}:
                raise Refusal(400, "freeze takes an empty JSON object")
            return world.freeze()
        if (method, path) not in (
            ("GET", "/view"),
            ("POST", "/send"),
            ("POST", "/route"),
        ):
            raise Refusal(404, "not found")
        role = world.authenticate(self.headers.get_all("Authorization", []))
        return world.handle(role, method, path, self.body() if method == "POST" else {})

    def serve(self, method: str) -> None:
        try:
            result = self.dispatch(method)
        except Refusal as error:
            self.reply(error.status, {"error": error.reason})
        except Exception:
            logger.exception("world request failed")
            self.reply(500, {"error": "world request failed"})
        else:
            self.reply(200, result)

    def do_GET(self) -> None:
        self.serve("GET")

    def do_POST(self) -> None:
        self.serve("POST")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--case", "--seed", type=int, default=os.environ.get("SUPPLY_CASE", "0")
    )
    parser.add_argument(
        "--token-root", type=Path, default=os.environ.get("SUPPLY_TOKEN_ROOT", "/run")
    )
    parser.add_argument(
        "--state-dir", type=Path, default=os.environ.get("SUPPLY_STATE_DIR", "/state")
    )
    parser.add_argument("--host", default=os.environ.get("SUPPLY_HOST", "0.0.0.0"))
    parser.add_argument(
        "--port", type=int, default=os.environ.get("SUPPLY_PORT", "8080")
    )
    args = parser.parse_args()
    world = World(
        args.case, args.state_dir, os.environ.get("SUPPLY_TICKET", "standalone")
    )
    with WorldServer(world, (args.host, args.port)) as server:
        publish_tokens(args.token_root, world.tokens)
        server.serve_forever()


if __name__ == "__main__":
    main()
