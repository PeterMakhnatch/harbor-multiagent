from __future__ import annotations

import json
import traceback
from typing import Any

import httpx
import pytest

from harbor.environments.sbx.cloud import process
from harbor.environments.sbx.cloud.http import ApiError
from tests.unit.environments.sbx.test_process import chunk, clients, page
from tests.unit.environments.sbx.test_process import endpoints as endpoints

SECRET = "private-command-or-env-value"


@pytest.mark.parametrize(
    ("changes", "field"),
    [
        ({"command": None}, "command"),
        ({"command": [SECRET]}, "command"),
        ({"command": f"{SECRET}\x00"}, "command"),
        ({"command": f"{SECRET}\ud800"}, "command"),
        ({"cwd": 42}, "cwd"),
        ({"cwd": f"{SECRET}\x00"}, "cwd"),
        ({"cwd": f"{SECRET}\udfff"}, "cwd"),
        ({"env": SECRET}, "env"),
        ({"env": [()]}, "env"),
        ({"env": {1: SECRET}}, "env key"),
        ({"env": {"": SECRET}}, "env key"),
        ({"env": {f"{SECRET}=x": "value"}}, "env key"),
        ({"env": {f"{SECRET}\x00": "value"}}, "env key"),
        ({"env": {f"{SECRET}\ud800": "value"}}, "env key"),
        ({"env": {SECRET: 1}}, "env value"),
        ({"env": {"KEY": f"{SECRET}\x00"}}, "env value"),
        ({"env": {"KEY": f"{SECRET}\udfff"}}, "env value"),
        ({"user": [SECRET]}, "user"),
        ({"user": True}, "user"),
        ({"user": f"{SECRET}\x00"}, "user"),
        ({"timeout_sec": True}, "timeout"),
        ({"timeout_sec": SECRET}, "timeout"),
        ({"timeout_sec": 0}, "timeout"),
        ({"timeout_sec": -1}, "timeout"),
        ({"timeout_sec": float("nan")}, "timeout"),
        ({"timeout_sec": float("inf")}, "timeout"),
        ({"timeout_sec": 10**1000}, "timeout"),
    ],
)
async def test_invalid_request_has_no_remote_effects(endpoints, changes, field):
    endpoint = endpoints()
    owner = clients(endpoint)
    arguments: dict[str, Any] = {"command": SECRET, "env": {"KEY": SECRET}}
    command = process.Command(**(arguments | changes))
    with pytest.raises(ValueError, match=field) as caught:
        await process.execute(owner, command)
    assert SECRET not in "".join(traceback.format_exception(caught.value))
    assert SECRET not in repr(command)
    assert not endpoint.created
    assert not endpoint.cursors
    assert not endpoint.list_requests
    assert not endpoint.signals
    assert owner.command_usable


async def test_invalid_effective_timeout_has_no_remote_effects(endpoints):
    endpoint = endpoints()
    owner = clients(endpoint, command_timeout=float("inf"))
    with pytest.raises(ValueError, match="timeout"):
        await process.execute(owner, process.Command(""))
    assert not endpoint.created
    assert not endpoint.list_requests
    assert owner.command_usable


async def test_direct_create_rejects_invalid_body_before_request(endpoints):
    endpoint = endpoints()
    owner = clients(endpoint)
    command = process.Command(f"{SECRET}\x00")
    outcome = process.CreationOutcome()
    with pytest.raises(ValueError, match="command"):
        process.request(command, "session")
    with pytest.raises(ValueError, match="command"):
        await process.create_process(owner, command, "session", outcome)
    assert not endpoint.created
    assert not outcome.confirmed
    assert not outcome.uncertain


@pytest.mark.parametrize(
    ("command", "cwd", "user", "timeout"),
    [("", "", None, None), ("printf 'é\\n'\ntrue", "../work space", 0, 0.5)],
)
async def test_valid_arguments_reach_wire_unchanged(
    endpoints, command, cwd, user, timeout
):
    endpoint = endpoints([{"exited": {}}])
    env = {"key-with.dot": "", "SECRET": f"{SECRET}\n'=é"}
    spec = process.Command(command, cwd=cwd, env=env, user=user, timeout_sec=timeout)
    result = await process.execute(clients(endpoint), spec)
    request = endpoint.created[0]
    body = json.loads(request.content)
    assert body == {
        "cmd": ["bash", "-c", 'exec bash -c "$1" </dev/null', "harbor", command],
        "workingDir": cwd,
        "env": env,
        "user": "" if user is None else str(user),
        "session": request.headers["Idempotency-Key"],
    }
    assert result.return_code == 0
    assert SECRET not in repr(spec)
    assert command == "" or command not in repr(spec)


async def test_create_error_message_does_not_echo_request(endpoints):
    endpoint = endpoints()
    endpoint.create_error = ApiError(
        httpx.Response(400, json={"code": "invalidArgument", "message": SECRET})
    )
    with pytest.raises(ApiError) as caught:
        await process.execute(
            clients(endpoint), process.Command(SECRET, env={"KEY": SECRET})
        )
    assert caught.value is endpoint.create_error
    assert SECRET not in "".join(traceback.format_exception(caught.value))


@pytest.mark.parametrize("data", ["AA=", "AAAA=", "AAAA====", f"{SECRET}!"])
async def test_invalid_base64_padding_or_alphabet_does_not_advance_sequence(data):
    capture = process.Capture(1024)
    with pytest.raises(ValueError, match="base64") as caught:
        await capture.accept({"streamSequence": "1", "stream": "stdout", "data": data})
    assert SECRET not in "".join(traceback.format_exception(caught.value))
    assert capture.sequence == 0
    assert not capture.stdout


async def test_oversized_chunk_rejected_before_base64_decode(monkeypatch):
    capture = process.Capture(3)
    await capture.accept(chunk(b"ab", 1, "stderr"))
    oversized = chunk(b"cdef", 2)
    monkeypatch.setattr(
        process.base64,
        "b64decode",
        lambda *_a, **_kw: pytest.fail("oversized chunk decoded"),
    )
    with pytest.raises(RuntimeError, match="max_output_bytes"):
        await capture.accept(oversized)
    assert capture.sequence == 1
    assert capture.stderr == b"ab"
    assert not capture.stdout


async def test_exact_uint64_and_utf8_with_replayed_chunks(endpoints):
    first = chunk(b"\xe2\x82", 1)
    last = chunk(b"\xac", 2**64 - 1)
    endpoint = endpoints([page(first), page(first, first, last, exit_code=-(2**31))])
    emitted = []

    async def callback(text, stream):
        emitted.append((text, stream))

    result = await process.execute(clients(endpoint), process.Command(""), callback)
    assert (result.stdout, result.return_code) == ("€", -(2**31))
    assert emitted == [("€", "stdout")]
    assert endpoint.cursors == [0, 1]


@pytest.mark.parametrize(
    ("output", "message"),
    [
        (
            page(chunk(b"third", 3), chunk(b"second", 2), exit_code=0)
            | {"nextResumeFrom": "3"},
            "streamSequence",
        ),
        (page(chunk(b"output", 1)) | {"nextResumeFrom": "9" * 5000}, "uint64"),
        (page(chunk(b"output", 1), exit_code=2**31), "int32"),
        (page(chunk(b"output", 1), exit_code=-(2**31) - 1), "int32"),
    ],
)
async def test_malformed_output_terminates_session(endpoints, output, message):
    endpoint = endpoints([output])
    endpoint.list_pages = [{"processes": [{"name": "processes/one"}]}, {}]
    owner = clients(endpoint)
    with pytest.raises((ValueError, RuntimeError), match=message):
        await process.execute(owner, process.Command(""))
    assert endpoint.cursors == [0]
    assert len(endpoint.signals) == 1
    assert not endpoint.list_pages
    assert owner.command_usable


async def test_invalid_terminal_metadata_does_not_emit_page_output(endpoints):
    endpoint = endpoints([page(chunk(b"output", 1), exit_code=0) | {"exited": []}])
    emitted = []

    async def callback(text, stream):
        emitted.append((text, stream))

    with pytest.raises(ValueError, match="exited"):
        await process.execute(clients(endpoint), process.Command(""), callback)
    assert emitted == []


async def test_replay_does_not_hide_invalid_stream(endpoints):
    endpoint = endpoints(
        [page(chunk(b"first", 1)), page(chunk(b"first", 1, SECRET), exit_code=0)]
    )
    with pytest.raises(RuntimeError, match="Unexpected output stream") as caught:
        await process.execute(clients(endpoint), process.Command(""))
    assert SECRET not in "".join(traceback.format_exception(caught.value))
    assert endpoint.cursors == [0, 1]
    assert len(endpoint.list_requests) == 1
