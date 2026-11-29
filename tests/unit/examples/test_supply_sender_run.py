import json
from decimal import Decimal

import pytest

from examples.seatlab.supply_partners import direct, sender_run, sender_study
from examples.seatlab.visibility import deepseek, spend


@pytest.fixture
def study(tmp_path):
    folder = tmp_path / "study"
    pin = sender_study.prepare(folder)["registration_sha256"]
    ticket = sender_run.worklist(folder, pin)["cells"][0]["ticket"]
    return folder, pin, ticket


def test_low_balance_creates_neither_first_attempt_nor_native_world(study, monkeypatch):
    folder, pin, ticket = study

    def unavailable():
        raise deepseek.SeatUnavailable("balance_below_minimum")

    monkeypatch.setattr(deepseek, "preflight", unavailable)
    monkeypatch.setattr(direct, "bind_trial", lambda _: pytest.fail("unfunded start"))
    with pytest.raises(deepseek.SeatUnavailable, match="balance_below_minimum"):
        sender_run.run(folder, pin, ticket)
    assert not (folder / f"{ticket}.first-attempt").exists()
    assert not list((folder / "trials").iterdir())


def test_modified_config_cannot_enter_balance_check(study, monkeypatch):
    folder, pin, ticket = study
    issued = folder / "configs" / f"{ticket}.json"
    config = json.loads(issued.read_bytes())
    config["trials_dir"] = str(folder.parent / "unregistered-trials")
    issued.write_text(json.dumps(config))
    monkeypatch.setattr(
        deepseek, "preflight", lambda: pytest.fail("unexpected preflight")
    )
    with pytest.raises(ValueError, match="issued config differs"):
        sender_run.run(folder, pin, ticket)


def test_failed_native_attempt_cannot_be_replaced(study, monkeypatch):
    folder, pin, ticket = study

    async def failed_native(request):
        assert request["trial_name"] == ticket
        assert (folder / f"{ticket}.first-attempt").is_file()
        raise RuntimeError("native could not start")

    monkeypatch.setattr(deepseek, "preflight", lambda: {"balance_ok": True})
    monkeypatch.setattr(sender_run, "_bind_if_unspent", lambda _: None)
    monkeypatch.setattr(sender_run, "_native_run", failed_native)
    with pytest.raises(RuntimeError, match="native could not start"):
        sender_run.run(folder, pin, ticket)
    with pytest.raises(ValueError, match="reruns are not eligible"):
        sender_run.run(folder, pin, ticket)
    report = sender_run.report(folder, pin, None, None)
    assert report["coverage"] == {
        "requested": 36,
        "observed": 0,
        "unknown": 36,
        "complete": False,
    }
    assert report["decision"]["verdict"] == "insufficient"
    assert all(
        row["reward"] is None for case in report["cases"] for row in case["rows"]
    )


def test_existing_spend_or_missing_ledger_cannot_start_another_trial(
    study, monkeypatch
):
    folder, pin, ticket = study
    ledger = folder / "private-ledger"
    ledger.mkdir(mode=0o700)
    monkeypatch.setenv("SEATLAB_SPEND_DIR", str(ledger))
    monkeypatch.setattr(deepseek, "preflight", lambda: {"balance_ok": True})
    monkeypatch.setattr(
        direct, "bind_trial", lambda _: pytest.fail("ineligible ticket")
    )
    with pytest.raises(ValueError, match="cannot read"):
        sender_run.run(folder, pin, ticket)
    assert not (ledger / "direct-flash.sqlite3").exists()
    spend.initialize(ledger, Decimal("3.00"), Decimal("0.72"))
    spend.reserve(ticket, "supply_orders", balance_usd=Decimal("3.00"))
    with pytest.raises(ValueError, match="already records"):
        sender_run.run(folder, pin, ticket)
    assert not (folder / f"{ticket}.first-attempt").exists()
    assert not list((folder / "trials").iterdir())
