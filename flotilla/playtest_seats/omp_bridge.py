"""Host-side loopback bridge from an omp seat to `omp auth-gateway stdio`, for one model.

The seat's omp has no credentials: its models.yml sends the model's provider to this bridge with the pi-native
transport. The bridge runs outside the sandbox, starts one `omp auth-gateway stdio` (the host's own logins; no
listener, no token file), and forwards only `GET /v1/pi/models` and `POST /v1/pi/stream` for the one allowed model.
A per-bridge random bearer, written to a 0600 file, gates the loopback port. Every call is logged with the model
that answered; an answer from any other model is refused, so a gateway fallback never reaches a seat.
omp 19.2.1's stdio gateway answers `Unknown model` to the client's `modelId` field, so the bridge sends `model`.
"""

from __future__ import annotations

import argparse
import hashlib
import hmac
import itertools
import json
import os
import queue
import secrets
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

MAX_BODY = 64 * 1024 * 1024
GATEWAY_WAIT_SEC = 1800


class Gateway:
    def __init__(self, binary: str, log_dir: Path):
        self.ids = itertools.count(1)
        self.waiting: dict[int, queue.Queue] = {}
        self.lock = threading.Lock()
        self.stderr = (log_dir / "gateway.stderr").open("ab")
        self.process = subprocess.Popen([binary, "auth-gateway", "stdio"], stdin=subprocess.PIPE,
                                        stdout=subprocess.PIPE, stderr=self.stderr)
        ready = json.loads(self.process.stdout.readline())
        assert ready.get("ready") is True, ready
        self.version = ready.get("version")
        threading.Thread(target=self.read, daemon=True).start()

    def read(self) -> None:
        for line in self.process.stdout:
            reply = json.loads(line)
            with self.lock:
                waiter = self.waiting.pop(reply.get("id"), None)
            if waiter is not None:
                waiter.put(reply)
        with self.lock:
            waiters, self.waiting = list(self.waiting.values()), {}
        for waiter in waiters:
            waiter.put({"status": 502, "body": {"error": {"type": "api_error", "message": "gateway exited"}}})

    def call(self, path: str, body: dict | None) -> dict:
        request_id = next(self.ids)
        waiter: queue.Queue = queue.Queue(maxsize=1)
        line = {"id": request_id, "path": path} | ({"body": body} if body is not None else {"method": "GET"})
        with self.lock:
            self.waiting[request_id] = waiter
            self.process.stdin.write((json.dumps(line) + "\n").encode())
            self.process.stdin.flush()
        try:
            return waiter.get(timeout=GATEWAY_WAIT_SEC)
        except queue.Empty:
            with self.lock:
                self.waiting.pop(request_id, None)
            return {"status": 504, "body": {"error": {"type": "timeout_error", "message": "gateway timeout"}}}


def sse_events(text: str) -> list[dict]:
    events = []
    for block in text.split("\n\n"):
        data = "\n".join(line[5:].lstrip() for line in block.splitlines() if line.startswith("data:"))
        if data and data != "[DONE]":
            try:
                events.append(json.loads(data))
            except ValueError:
                continue
    return events


def answered_by(events: list[dict]) -> tuple[str | None, str | None, dict | None, str | None]:
    for event in reversed(events):
        if event.get("type") in ("done", "error"):
            message = event.get("message") or event.get("error") or {}
            model = f"{message.get('provider')}/{message.get('model')}" if message.get("model") else None
            return model, message.get("stopReason") or event.get("reason"), message.get("usage"), \
                message.get("errorMessage") or event.get("errorMessage")
    return None, None, None, None


class Bridge:
    def __init__(self, model: str, gateway: Gateway, token: str, log_dir: Path):
        self.model, self.gateway, self.token, self.log_dir = model, gateway, token, log_dir
        self.log_lock = threading.Lock()
        self.prompts = log_dir / "system-prompts"
        self.prompts.mkdir(exist_ok=True)

    def log(self, row: dict) -> None:
        with self.log_lock, (self.log_dir / "calls.jsonl").open("a") as log:
            log.write(json.dumps(row) + "\n")

    def keep_prompt(self, context: dict) -> str:
        text = json.dumps({"systemPrompt": context.get("systemPrompt"),
                           "tools": [tool.get("name") for tool in context.get("tools") or []]}, indent=2)
        digest = hashlib.sha256(text.encode()).hexdigest()[:16]
        path = self.prompts / f"{digest}.json"
        if not path.exists():
            path.write_text(text + "\n")
        return digest

    def models(self) -> tuple[int, bytes, str]:
        reply = self.gateway.call("/v1/pi/models", None)
        body = reply.get("body")
        if reply.get("status") == 200 and isinstance(body, dict):
            body = {**body, "models": [m for m in body.get("models", [])
                                       if f"{m.get('provider')}/{m.get('id')}" == self.model]}
        return reply.get("status", 502), json.dumps(body).encode(), "application/json"

    def stream(self, body: dict, seat: str | None) -> tuple[int, bytes, str]:
        started = time.time()
        context = body.get("context") if isinstance(body.get("context"), dict) else {}
        row = {"ts": started, "seat_header": seat, "model_requested": body.get("modelId") or body.get("model"),
               "options": {k: (body.get("options") or {}).get(k) for k in ("reasoning", "maxTokens", "sessionId")},
               "messages": len(context.get("messages") or []), "prompt": self.keep_prompt(context)}
        if row["model_requested"] != self.model:
            row |= {"status": 404, "refused": "model not served by this bridge"}
            self.log(row)
            return 404, json.dumps({"error": {"type": "not_found_error", "message": "unknown model"}}).encode(), \
                "application/json"
        forwarded = {key: value for key, value in body.items() if key not in ("modelId", "model")}
        reply = self.gateway.call("/v1/pi/stream", forwarded | {"model": self.model})
        status, payload = reply.get("status", 502), reply.get("body")
        row |= {"status": status, "seconds": round(time.time() - started, 2)}
        if status == 200 and isinstance(payload, str):
            model, stop, usage, error = answered_by(sse_events(payload))
            row |= {"model_answered": model, "stop": stop, "usage": usage, "error": error}
            if model is not None and model != self.model:
                row |= {"status": 502, "refused": "answered by another model"}
                self.log(row)
                return 502, json.dumps({"error": {"type": "api_error",
                                                  "message": "bridge refused a substitute model"}}).encode(), \
                    "application/json"
            self.log(row)
            return 200, payload.encode(), "text/event-stream"
        row["error"] = payload
        self.log(row)
        return status, json.dumps(payload).encode(), "application/json"


def handler_for(bridge: Bridge):
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def authorized(self) -> bool:
            sent = self.headers.get("Authorization", "")
            return hmac.compare_digest(sent.encode(), f"Bearer {bridge.token}".encode())

        def reply(self, status: int, body: bytes, kind: str) -> None:
            self.send_response(status)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def refuse(self, status: int, message: str) -> None:
            self.reply(status, json.dumps({"error": message}).encode(), "application/json")

        def do_GET(self) -> None:
            if not self.authorized():
                return self.refuse(401, "unauthorized")
            if self.path.split("?")[0].rstrip("/") != "/v1/pi/models":
                return self.refuse(404, "not served")
            self.reply(*bridge.models())

        def do_POST(self) -> None:
            if not self.authorized():
                return self.refuse(401, "unauthorized")
            if self.path.split("?")[0].rstrip("/") != "/v1/pi/stream":
                return self.refuse(404, "not served")
            length = int(self.headers.get("Content-Length") or 0)
            if not 0 < length <= MAX_BODY:
                return self.refuse(413, "bad length")
            try:
                body = json.loads(self.rfile.read(length))
            except ValueError:
                return self.refuse(400, "bad json")
            if not isinstance(body, dict):
                return self.refuse(400, "bad body")
            self.reply(*bridge.stream(body, self.headers.get("x-omp-hostname")))

        def log_message(self, format: str, *args) -> None:
            pass

    return Handler


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", required=True, help="exact provider/id served to seats")
    parser.add_argument("--log-dir", type=Path, required=True)
    parser.add_argument("--port", type=int, default=0)
    parser.add_argument("--omp", default=os.environ.get("OMP_BIN") or "omp")
    args = parser.parse_args()
    assert "/" in args.model, args.model
    args.log_dir.mkdir(parents=True, exist_ok=True)
    token = secrets.token_hex(24)
    token_file = args.log_dir / "bridge.token"
    token_file.touch(mode=0o600)
    token_file.write_text(token)
    gateway = Gateway(args.omp, args.log_dir)
    server = ThreadingHTTPServer(("127.0.0.1", args.port), handler_for(Bridge(args.model, gateway, token, args.log_dir)))
    (args.log_dir / "bridge.json").write_text(json.dumps({
        "url": f"http://127.0.0.1:{server.server_address[1]}", "model": args.model, "pid": os.getpid(),
        "gateway_version": gateway.version, "token_file": str(token_file)}) + "\n")
    print(f"bridge {args.model} on http://127.0.0.1:{server.server_address[1]} (gateway {gateway.version})",
          flush=True)
    try:
        server.serve_forever()
    finally:
        gateway.process.stdin.close()
        gateway.process.wait(timeout=30)
        sys.stdout.flush()


if __name__ == "__main__":
    main()
