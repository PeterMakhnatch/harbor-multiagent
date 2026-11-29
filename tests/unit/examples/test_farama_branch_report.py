from pathlib import Path

import pytest

from examples.seatlab.handoff_channel import (
    game_report as report,
    game_report_html as html,
)


def test_reader_separates_changed_knowledge_from_a_changed_action(monkeypatch):
    pytest.importorskip("mpe2")
    monkeypatch.setenv("SDL_VIDEODRIVER", "dummy")
    directory, pin = report.sample("visible")
    redacted = report.build(directory, pin, reveal=False)
    heard = redacted["roles"]["listener_0"]
    changed = [r for r in heard["rows"] if r["fields"]]
    assert [
        (r["seat_turn"], r["old_action"], r["new_action"], r["fields"]) for r in changed
    ] == [(1, 4, 4, [{"field": "observation.delivered_symbol"}])]
    assert sum(r["branch_charge"] is not None for r in heard["rows"]) == 1
    assert changed[0]["branch_charge"]["usd"] == "0.000027264"
    assert "2 → 0" not in html.role_section("listener_0", heard)
    open_data = report.build(directory, pin, reveal=True)
    assert "2 → 0" in html.role_section("listener_0", open_data["roles"]["listener_0"])
    assert "<script" not in html.render(redacted)
    assert "<img" not in html.field(
        {"field": "<img>", "original": "<img>", "branch": "<script>"}
    )


def test_failed_pin_and_existing_destination_do_not_change_an_output(
    tmp_path: Path, monkeypatch
):
    pytest.importorskip("mpe2")
    monkeypatch.setenv("SDL_VIDEODRIVER", "dummy")
    directory, _ = report.sample("hidden")
    out = tmp_path / "result.html"
    assert (
        report.main(
            [
                "--directory",
                str(directory),
                "--pin",
                "sha256:" + "0" * 64,
                "--out",
                str(out),
            ]
        )
        == 2
        and not out.exists()
    )
    out.write_text("already here")
    assert (
        report.main(["--sample", "hidden", "--out", str(out)]) == 2
        and out.read_text() == "already here"
    )
