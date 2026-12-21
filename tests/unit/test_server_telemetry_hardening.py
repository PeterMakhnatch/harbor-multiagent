import json
from datetime import UTC, datetime
from io import BytesIO
from types import SimpleNamespace

import httpx
import pytest

from harbor.models.job.config import JobConfig
from harbor.server import _telemetry_sender as worker
from harbor.server import telemetry

PUBLIC_URL = "https://example.org/public"
PRIVATE_URL = "https://example.org/private"
SETTINGS = {
    "url": "https://example.org/batch/",
    "api_key": "test-key",
    "public_repos": [PUBLIC_URL],
    "max_events": 3,
    "max_bytes": 4096,
}


def encode(value):
    return json.dumps(value).encode()


def envelope(properties, repos=()):
    return encode({"body": {"event": "job", "properties": properties}, "repos": repos})


@pytest.fixture
def delivered(monkeypatch):
    events = []

    class Session:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def post(self, url, *, data, headers, timeout):
            events.extend(json.loads(data)["batch"])

    monkeypatch.setattr(worker.requests, "Session", Session)
    return events


@pytest.mark.parametrize(
    "settings_line",
    [b"", b"   ", b"{", b"\xff", b"null", b"[]", b"1", b"{}"],
)
def test_worker_ignores_invalid_settings(delivered, settings_line):
    worker.send(BytesIO(settings_line + b"\n" + envelope({})))
    assert not delivered


@pytest.mark.parametrize(
    "settings",
    [
        {key: value for key, value in SETTINGS.items() if key != "api_key"},
        {**SETTINGS, "api_key": None},
        {**SETTINGS, "public_repos": [[]]},
        {**SETTINGS, "public_repos": None},
    ],
)
def test_worker_rejects_invalid_delivery_settings(delivered, settings):
    worker.send(BytesIO(b"\n".join([encode(settings), envelope({})])))
    assert not delivered


@pytest.mark.parametrize(
    "url", ["ftp://example.org/batch", "file:///batch", "batch", None]
)
def test_worker_rejects_invalid_collector_urls(delivered, url):
    worker.send(BytesIO(b"\n".join([encode({**SETTINGS, "url": url}), envelope({})])))
    assert not delivered


@pytest.mark.parametrize("key", ["max_events", "max_bytes"])
@pytest.mark.parametrize("limit", [True, False, 0, -1, 1.5, 1.0, "3", None])
def test_worker_rejects_invalid_batch_limits(delivered, key, limit):
    worker.send(BytesIO(b"\n".join([encode({**SETTINGS, key: limit}), envelope({})])))
    assert not delivered


def test_worker_preserves_events_across_corrupt_lines(delivered):
    corrupt = [
        b"",
        b" \t ",
        b"{",
        b"\xff",
        b"null",
        b"[]",
        b"{}",
        b'{"body":null}',
        b'{"body":[]}',
        b'{"body":"invalid"}',
        b'{"body":{}}',
        b'{"body":{"event":false}}',
        b'{"body":{"event":"  "}}',
        envelope([]),
        *(
            envelope({"cost": value})
            for value in (float("nan"), float("inf"), -float("inf"))
        ),
    ]
    lines = [encode(SETTINGS), envelope({"index": 0})]
    for index, line in enumerate(corrupt, start=1):
        lines.extend([line, envelope({"index": index})])
    worker.send(BytesIO(b"\n".join(lines)))
    assert [event["properties"] for event in delivered] == [
        {"index": index} for index in range(len(corrupt) + 1)
    ]


@pytest.mark.parametrize(
    ("properties", "expected"),
    [
        ({}, ["public"]),
        ({"public_repo_refs": None}, ["public"]),
        ({"public_repo_refs": "invalid"}, ["public"]),
        ({"public_repo_refs": ["existing"]}, ["existing", "public"]),
        ({"public_repo_refs": ["public", "existing"]}, ["public", "existing"]),
    ],
)
def test_worker_enriches_public_refs_once(delivered, properties, expected):
    repos = [
        None,
        [PUBLIC_URL],
        [[], "invalid"],
        [PUBLIC_URL, None],
        [PUBLIC_URL, "public"],
        [PRIVATE_URL, "private"],
        [PUBLIC_URL, "public"],
    ]
    worker.send(BytesIO(b"\n".join([encode(SETTINGS), envelope(properties, repos)])))
    assert [event["properties"]["public_repo_refs"] for event in delivered] == [
        expected
    ]


@pytest.fixture
async def sender(monkeypatch, delivered):
    monkeypatch.setenv("HARBOR_TELEMETRY", "on")
    probes = []
    client = httpx.AsyncClient

    def probe(request):
        probes.append(request)
        if request.url.path == "/start":
            return httpx.Response(302, headers={"Location": PUBLIC_URL})
        return httpx.Response(200 if str(request.url) == PUBLIC_URL else 404)

    def spawn(events, *, public_repos=()):
        settings = encode({**SETTINGS, "public_repos": public_repos})
        worker.send(BytesIO(b"\n".join([settings, *events])))
        return SimpleNamespace(poll=lambda: 0)

    monkeypatch.setattr(
        telemetry.httpx,
        "AsyncClient",
        lambda **kwargs: client(transport=httpx.MockTransport(probe), **kwargs),
    )
    monkeypatch.setattr(telemetry, "spawn_sender", spawn)
    instance = telemetry.Sender("test-install")
    try:
        yield instance, probes, delivered
    finally:
        await instance.stop()


async def test_sender_skips_invalid_repo_urls_and_follows_get_redirect(sender):
    instance, probes, delivered = sender
    invalid_urls = [
        "ftp://example.org/repo",
        "file:///repo",
        "https://example.org/trailing ",
        " https://example.org/leading",
        "https://example.org/space here",
        "https://example.org/control\x00",
        "https://example.org/control\tchar",
        "https://example.org/control\nchar",
        "https://example.org/control\x7f",
    ]
    repos = [(url, "invalid") for url in invalid_urls]
    repos.extend([("http://example.org/start", "public"), (PUBLIC_URL, "public")])
    for properties in (
        {},
        {"public_repo_refs": False},
        {"public_repo_refs": ["public"]},
    ):
        assert instance.enqueue("job", properties, repos)
    await instance.drain()
    assert probes
    assert {(request.method, str(request.url)) for request in probes} == {
        ("GET", "http://example.org/start"),
        ("GET", PUBLIC_URL),
    }
    assert [event["properties"]["public_repo_refs"] for event in delivered] == [
        ["public"],
        ["public"],
        ["public"],
    ]


async def test_sender_rejects_unserializable_events_without_losing_valid_events(sender):
    instance, _, delivered = sender
    assert instance.enqueue("before", {"value": 1})
    for value in (float("nan"), float("inf"), -float("inf"), object()):
        assert not instance.enqueue("invalid", {"value": value})
    assert instance.enqueue("after", {"value": 2})
    await instance.drain()
    assert [(event["event"], event["properties"]) for event in delivered] == [
        ("before", {"value": 1}),
        ("after", {"value": 2}),
    ]


def test_meter_clamps_backwards_clock_and_negative_occupancy(monkeypatch):
    now = 0.0
    monkeypatch.setattr(telemetry, "time", SimpleNamespace(monotonic=lambda: now))
    meter = telemetry.Meter(2)
    meter.set(2)
    now = 5
    meter.tick()
    now = 3
    meter.tick()
    assert meter.value.unit_seconds == 10
    assert meter.value.at_capacity_seconds == 5
    meter.set(-4)
    meter.reset()
    now = 9
    meter.tick()
    assert meter.value.peak == 0
    assert meter.value.unit_seconds == 0
    assert meter.value.at_capacity_seconds == 0


@pytest.mark.parametrize(
    "update", [{"agents": []}, {"n_attempts": 0}, {"n_attempts": -1}]
)
def test_configuration_snapshot_with_nonpositive_multiplier(monkeypatch, update):
    monkeypatch.setenv("HARBOR_TELEMETRY", "on")
    config = JobConfig().model_copy(update=update)
    snapshot = telemetry.configuration_snapshot(config, [])
    assert snapshot["task_count"] == 0
    assert snapshot["n_total_trials"] == 0


def rollout(cost, reward, duration):
    return {
        "state": "finished",
        "is_latest_attempt": True,
        "n_errors": 0,
        "retry_of": None,
        "auto_retries": 0,
        "n_input_tokens": None,
        "n_cached_input_tokens": None,
        "n_output_tokens": None,
        "cost_usd": cost,
        "inference_request_count": 0,
        "duration_seconds": duration,
        "rewards": {"reward": reward},
        "reward_valid": True,
        "exception_types": [],
    }


@pytest.mark.parametrize("valid", [True, False])
async def test_finished_event_ignores_invalid_measurements(sender, valid):
    instance, _, delivered = sender
    rows = [
        rollout(value, value, value)
        for value in (
            float("nan"),
            float("inf"),
            -float("inf"),
            True,
            False,
            "invalid",
            None,
        )
    ]
    rows.append(rollout(None, None, -1))
    if valid:
        rows.extend([rollout(1.25, 1, 2), rollout(2.75, 3, 6)])
    config = JobConfig()
    now = datetime(2026, 1, 1, tzinfo=UTC)
    job = {
        "id": "job",
        "state": "finished",
        "concurrency": 1,
        "session_id": None,
        "created_at": now,
        "started_at": now,
        "finished_at": now,
        "rollout_seq": len(rows),
        "telemetry": {
            "client": "http",
            "properties": telemetry.configuration_snapshot(config, []),
        },
    }
    database = SimpleNamespace(
        telemetry_job=lambda job_id: job,
        telemetry_rollouts=lambda job_id, through_seq: rows,
        row=lambda *args, **kwargs: {"config": config.model_dump(mode="json")},
        save_telemetry=lambda jobs: None,
    )

    async def read(fn):
        return fn(database)

    collector = telemetry.ServerTelemetry(database, SimpleNamespace(read=read), 1, None)
    collector.sender = instance
    collector.job_changed(job["id"])
    await collector.drain()

    assert len(delivered) == 1
    event = delivered[0]["properties"]
    assert event["job_totals"]["completed_trials"] == len(rows)
    assert event["job_totals"]["cost_usd"] == (4.0 if valid else None)
    assert event["usage_delta"]["cost_usd"] == (4.0 if valid else None)
    assert event["reward_mean"] == (2.0 if valid else None)
    for statistic, expected in {
        "min": 2,
        "mean": 4,
        "p50": 4,
        "p95": 6,
        "max": 6,
    }.items():
        assert event[f"trial_duration_{statistic}_seconds"] == (
            expected if valid else None
        )
