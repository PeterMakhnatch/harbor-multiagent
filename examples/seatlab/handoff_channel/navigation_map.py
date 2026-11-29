import argparse
import html
import math
import sys
from pathlib import Path

from ... import native_evidence as e
from . import (
    aec_branch as branch,
    navigation_panel as panel,
    navigation_path as path,
    navigation_world as w,
)

W, H = 399, 219
INK = "#17283a"
MUTE = "#405971"
BASE = "#925022"
REPAIR = "#006f71"
GOAL = "#555194"


def fmt(x: float) -> str:
    return f"{x:.2f}"


def label(
    x: float,
    y: float,
    text: str,
    *,
    color: str = INK,
    size: int = 14,
    bold: bool = False,
) -> str:
    return f'<text x="{fmt(x)}" y="{fmt(y)}" fill="{color}" font-size="{size}" font-weight="{700 if bold else 400}">{html.escape(text)}</text>'


def route_cell(
    row: e.Record, a: path.Trail, b: path.Trail | None, turn: int, ox: int, oy: int
) -> str:
    e.require(
        b is None
        or (a.landmarks, a.target, a.received) == (b.landmarks, b.target, b.received),
        "layouts, targets or delivered sender symbols differ",
    )
    n = len(a.moves)
    e.require(0 <= turn <= n, "turn is outside the recorded episode")
    origin = a.landmarks[a.target]
    target = (origin[0], origin[1])
    trails = (a,) if b is None else (a, b)
    points = (
        list(a.landmarks)
        + [p for t in trails for p in t.positions]
        + [(target[0] - 0.1, target[1] - 0.1), (target[0] + 0.1, target[1] + 0.1)]
    )
    xs, ys = zip(*points, strict=True)
    dx = max(xs) - min(xs)
    dy = max(ys) - min(ys)
    scale = min((W - 48) / max(dx, 0.2), (H - 32) / max(dy, 0.2))
    cx = (max(xs) + min(xs)) * 0.5
    cy = (max(ys) + min(ys)) * 0.5

    def xy(p: path.Point) -> path.Point:
        return W / 2 + (p[0] - cx) * scale, H / 2 - (p[1] - cy) * scale

    def circle(p: path.Point, r: float, extra: str) -> str:
        x, y = xy(p)
        return f'<circle cx="{fmt(x)}" cy="{fmt(y)}" r="{fmt(r)}" {extra}/>'

    def line(t: path.Trail, color: str, style: str) -> str:
        pts = " ".join(
            f"{fmt(x)},{fmt(y)}" for x, y in map(xy, t.positions[: turn + 1])
        )
        return f'<polyline points="{pts}" fill="none" stroke="{color}" stroke-width="2.7" stroke-linecap="round" stroke-linejoin="round" {style}/>'

    seed = row["seed"]
    context = f"Layout {seed}. Original distance {a.terminal_distance:.3f}. " + (
        f"Reference listener distance {b.terminal_distance:.3f}."
        if b
        else "Changed speaker view; replacement not identified."
    )
    out = [
        f'<g transform="translate({ox} {oy})" role="group" aria-label="{html.escape(context)}"><title>{html.escape(context)}</title><rect width="{W}" height="{H + 91}" rx="10" fill="#fff" stroke="#c4d0d8"/>',
        label(17, 24, f"Layout {seed}", size=17, bold=True),
        '<g transform="translate(0 32)">',
    ]
    out.append(
        circle(
            target, scale * 0.1, f'fill="#e7e4f8" stroke="{GOAL}" stroke-width="1.2"'
        )
    )
    out.append(circle(target, 2.1, f'fill="{GOAL}"'))
    for i, p in enumerate(a.landmarks):
        lx, ly = xy(p)
        if i != a.target:
            out.append(
                f'<path d="M{fmt(lx - 3)} {fmt(ly - 3)}l6 6m-6 0l6 -6" fill="none" stroke="#a5b1bb" stroke-width="1.5"/>'
            )
    if b is not None:
        out.append(line(b, REPAIR, ""))
    out.append(line(a, BASE, 'stroke-dasharray="6 5"'))
    out.append(
        circle(a.positions[0], 3.0, 'fill="white" stroke="#17283a" stroke-width="1.7"')
    )
    out.append(
        circle(a.positions[turn], 3.6, f'fill="white" stroke="{BASE}" stroke-width="2"')
    )
    if b is not None:
        x, y = xy(b.positions[turn])
        out.append(
            f'<path d="M{fmt(x)} {fmt(y - 4.8)}l4.8 4.8l-4.8 4.8l-4.8 -4.8Z" fill="{REPAIR}" stroke="white" stroke-width="1.2"/>'
        )

    def dist(t: path.Trail) -> float:
        return math.dist(t.positions[turn], target)

    out.append("</g>")
    out.append(
        label(
            17, H + 51, f"Original listener: {dist(a):.3f} units", color=BASE, bold=True
        )
    )
    out.append(
        label(
            17,
            H + 74,
            f"Reference listener: {dist(b):.3f} units"
            if b is not None
            else "Reference listener: no comparable result",
            color=REPAIR,
            bold=True,
        )
    )
    out.append("</g>")
    return "".join(out)


def render(manifest: Path, pin: str, turn: int, seed: int | None) -> str:
    meta, rows = panel.audit(manifest, pin)
    plan = branch.load(manifest, pin)
    e.require(type(turn) is int and 0 <= turn <= 25, "turn must be between 0 and 25")
    view = [r for r in rows if seed is None or r["seed"] == seed]
    e.require(bool(view), "no completed team matches the selected seed")
    cols = min(2, len(view))
    width = 34 + cols * (W + 15)
    height = 224 + ((len(view) + cols - 1) // cols) * (H + 108)
    out = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" viewBox="0 0 {width} {height}" role="img" aria-labelledby="title about" font-family="system-ui, sans-serif"><title id="title">Which agent missed the goal?</title><desc id="about">Native navigation paths on {len(view)} enrolled layouts, after {turn} of 25 moves. Brown dashed paths show the original model. Solid teal paths change only the listener. Each violet disk is the goal, with radius 0.1 world units. Each panel preserves distances on both axes. Exact distances are written under it.</desc><rect width="100%" height="100%" fill="#f4f7fa"/>',
        label(
            20, 26, "SEATLAB   /   MULTI-AGENT REPLAY", color=MUTE, size=12, bold=True
        ),
        label(20, 60, "Which agent missed the goal?", size=27, bold=True),
        label(
            20,
            86,
            f"Farama speaker–listener  ·  Turn {turn} of 25  ·  Goal radius 0.1",
            color=MUTE,
        ),
        label(
            20,
            108,
            "Same layout. Same speaker messages. Only the listener changes.",
            color=MUTE,
            size=12,
        ),
        label(
            20,
            133,
            "Dashed brown: MiMo listener     Solid teal: reference listener",
            size=12,
            bold=True,
        ),
        label(
            20,
            152,
            "Violet disk: private target     Gray ×: other landmark     Hollow dot: start",
            size=11,
        ),
        label(
            20,
            179,
            f"Full cohort at turn 25: {meta['original_goals']}/{meta['completed_source_teams']} original goals; {meta['receiver_swap_goals_among_identified']}/{meta['identified_receiver_swaps']} with the reference listener.",
            size=13,
            bold=True,
        ),
    ]
    for i, row in enumerate(view):
        slot = f"world-{row['seed']}"
        source = branch.load(manifest.parent / (slot + ".json"), plan["files"][slot])
        a = path.trace(source["original"])
        proof = source["native"][w.LISTENER]
        b = path.trace(proof) if proof is not None else None
        out.append(
            route_cell(
                row,
                a,
                b,
                turn,
                17 + (i % cols) * (W + 15),
                197 + (i // cols) * (H + 108),
            )
        )
    out.append(
        label(
            20,
            height - 10,
            "Reviewer view only. The game does not give target identity to the listener.",
            color=MUTE,
            size=11,
        )
    )
    out.append("</svg>")
    return "\n".join(out) + "\n"


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(
        description="Draw verified stock navigation paths as standalone SVG. No servers, external assets or model requests."
    )
    p.add_argument("panel", type=Path)
    p.add_argument("--pin", required=True)
    p.add_argument("--turn", type=int, default=25)
    p.add_argument("--world", type=int)
    p.add_argument("--out", type=Path, required=True)
    a = p.parse_args(argv)
    try:
        svg = render(a.panel, a.pin, a.turn, a.world)
        with a.out.open("x", encoding="utf-8") as f:
            f.write(svg)
        return 0
    except (
        OSError,
        e.Invalid,
        e.Incomplete,
        ValueError,
        IndexError,
        KeyError,
        TypeError,
        ImportError,
    ) as err:
        print(str(err), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
