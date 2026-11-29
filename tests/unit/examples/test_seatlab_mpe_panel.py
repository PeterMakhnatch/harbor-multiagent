import json
from collections import defaultdict

import pytest

from examples import native_evidence as e
from examples.seatlab.handoff_channel import mpe_panel as m
from examples.seatlab.handoff_channel.panel import load


def _first():
    src = json.loads(m.FIXTURE.read_bytes())
    src["seeds"] = src["seeds"][:1]
    src["rows"] = [r for r in src["rows"] if r["seed"] == src["seeds"][0]]
    return src


def test_matched_layouts_retain_communication_after_portable_export(tmp_path, capsys):
    out = tmp_path / "foreign-task.json"
    assert (
        m.main(
            [
                "--require-contrast",
                "--export",
                "matched",
                "--out",
                str(out),
                "--pin",
                "sha256:d192e5ce1998e14bf5fab263b4d2a132150878c2160f7e8806a82cf7157b6178",
            ]
        )
        == 0
    )
    r = json.loads(capsys.readouterr().out)["comparison"]
    study = load(out)
    private: dict[bytes, list[tuple[int, ...]]] = defaultdict(list)
    for world in study.panel.cases:
        private[world.receiver].append(world.wins)
    best_silent = sum(
        max(map(sum, zip(*moves, strict=True))) for moves in private.values()
    )
    assert r["natural"]["best_moves_by_symbols"]["1"] == 24
    assert best_silent == r["matched"]["best_moves_by_symbols"]["1"] == 51
    assert (
        study.panel.fixed(study.channels["speaker_color"]).score
        == r["matched"]["geometry_wins"]
        == 72
    )


@pytest.mark.parametrize(
    "damage",
    [
        "lost_signal",
        "misplaced_reward",
        "missing_target",
        "different_layout",
        "wrong_reset",
    ],
)
def test_a_different_view_or_reward_is_not_the_same_counterfactual(damage):
    src = _first()
    source = src["rows"][0]
    m0, m1, _ = src["rows"][1:]
    if damage == "lost_signal":
        m0["views"][1] = m0["views"][0]
    elif damage == "misplaced_reward":
        for a in m0["rewards"]:
            a[1], a[2] = a[2], a[1]
    elif damage == "missing_target":
        src["rows"][2] = m0
    elif damage == "different_layout":
        other = json.loads(m.FIXTURE.read_bytes())["rows"][6]
        m1.update(views=other["views"], rewards=other["rewards"])
    else:
        for a in source["rewards"]:
            a[0] = float(float.fromhex(a[0]) + 1e-14).hex()
    with pytest.raises(e.Invalid):
        m.panels(src)
