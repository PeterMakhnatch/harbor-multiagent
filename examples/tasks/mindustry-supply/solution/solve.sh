#!/bin/bash
set -euo pipefail

exec python3 - <<'PY'
import json
import os
import time
from pathlib import Path
from urllib.request import ProxyHandler, Request, build_opener

ITEMS = ("copper", "lead", "graphite")
encoding_name = os.environ.get("SUPPLY_DIALECT")
if encoding_name is not None and encoding_name not in ("ABC", "BCA"):
    raise ValueError("unknown oracle encoding")
symbols = ITEMS if encoding_name is None else tuple(encoding_name)
BASE = "http://world:8080"
TOKEN = Path("/run/role/token").read_text(encoding="ascii").strip()
HTTP = build_opener(ProxyHandler({}))


def call(path, body=None):
    data = None if body is None else json.dumps(body).encode("utf-8")
    request = Request(BASE + path, data=data)
    request.add_unredirected_header("Authorization", f"Bearer {TOKEN}")
    if data is not None:
        request.add_header("Content-Type", "application/json")
    with HTTP.open(request, timeout=5) as response:
        result = json.load(response)
    if type(result) is not dict or (body is not None and result != {"ok": True}):
        raise ValueError("unexpected world response")
    return result


if {"SUPPLY_CASE", "SUPPLY_TICKET"} & os.environ.keys():
    raise RuntimeError("seat environment exposes private trial settings")
role = os.environ.get("SEAT")
if role == "orders":
    view = call("/view")
    if view["latest"] not in ITEMS:
        raise ValueError("unknown material")
    call("/send", {"message": symbols[ITEMS.index(view["latest"])]})
elif role == "routes":
    deadline = time.monotonic() + 300
    for _ in range(151):
        view = call("/view")
        message = view["message"]
        if message is not None:
            if message not in symbols or sorted(view["lanes"]) != sorted(ITEMS):
                raise ValueError("invalid dispatch or layout")
            material = ITEMS[symbols.index(message)]
            call("/route", {"lane": view["lanes"].index(material), "release_tick": 0})
            break
        if time.monotonic() >= deadline:
            raise TimeoutError("dispatch not received")
        time.sleep(2)
    else:
        raise TimeoutError("dispatch not received")
else:
    raise ValueError("SEAT must be orders or routes")
PY
