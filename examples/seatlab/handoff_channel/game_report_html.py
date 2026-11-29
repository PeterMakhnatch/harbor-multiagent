import json
from html import escape

from ... import native_evidence as e

CSS = """*{box-sizing:border-box}html{color-scheme:light}body{margin:0;background:#f4f5f2;color:#1c2722;font:16px/1.52 system-ui,sans-serif}main{max-width:960px;margin:auto;padding:38px 24px 64px}header,section{background:#fff;border:1px solid #cfd8d2;border-radius:10px;margin:0 0 17px;padding:21px 24px}header{border-top:5px solid #156a51}h1,h2,h3,p{margin:0 0 .55em}h1{font-size:clamp(1.7rem,4vw,2.55rem);line-height:1.14;letter-spacing:-.035em}h2{font-size:1.3rem;line-height:1.3}p:last-child{margin-bottom:0}.kicker,th,.badge{font-size:.77rem;letter-spacing:.045em;font-weight:700}.kicker{color:#28654e;text-transform:uppercase}.muted,small{color:#4d5c53}code{font-size:.86em;overflow-wrap:anywhere}nav{display:flex;flex-wrap:wrap;gap:8px;margin:10px 0 18px}a{color:#075f49;text-decoration-thickness:2px}nav a{padding:5px 11px;border-radius:5px;background:#e5eee8}.cards{display:grid;grid-template-columns:repeat(auto-fit,minmax(126px,1fr));gap:10px;margin-top:17px}.card{border:1px solid #d5dfd8;border-radius:6px;padding:9px 12px;background:#f7faf7}.card b{font-size:1.55rem;display:block;font-variant-numeric:tabular-nums}.card span{font-size:.86rem}.scroll{overflow:auto;max-width:100%}table{border-collapse:collapse;width:100%;font-size:.9rem;font-variant-numeric:tabular-nums}th,td{text-align:left;padding:7px 8px;border-bottom:1px solid #e0e6e2;vertical-align:top}th{color:#3c5249;background:#f2f6f3;white-space:nowrap}summary{font-weight:650;color:#075f49;cursor:pointer}details{margin-top:11px}summary:focus-visible,a:focus-visible{outline:3px solid #2868d8;outline-offset:3px}.badge{display:inline-block;border-radius:3px;padding:1px 5px;white-space:nowrap;background:#e9f0eb;color:#314b3a}.new_call{color:#19457b;background:#e8effa}.changed_action{color:#673e05;background:#fff1d3}.mono{font-family:ui-monospace,monospace;font-size:.8em}.field{font-family:ui-monospace,monospace;overflow-wrap:anywhere}dt{font-weight:600}dd{margin:0 0 6px}.note{padding:.55em .8em;border-left:3px solid #97b9a8;background:#f6f9f7}@media(max-width:620px){main{padding:16px 9px 40px}header,section{padding:15px 12px}.cards{grid-template-columns:repeat(2,1fr)}th,td{padding:5px}.kicker{font-size:.72rem}}@media print{body{background:white}main{max-width:none;padding:0}nav{display:none}section,header{break-inside:avoid}.scroll{overflow:visible}}"""
LABELS = {
    "new_call": "New model call",
    "changed_action": "Forced edit",
    "recorded_response": "Reused reply",
    "recorded_prefix": "Original prefix",
    "not_reached": "Not reached",
}
NAMES = {"speaker-listener": "Cooperative navigation", "tic-tac-toe": "Tic-tac-toe"}
PROFILES = {
    "message": "symbol visible",
    "neither": "symbol hidden",
    "reward": "reward visible",
    "both": "symbol and reward visible",
    "board": "board visible",
}


def text(value: object) -> str:
    return escape(str(value), quote=True)


def count(n: int, phrase: str) -> str:
    return f"{n} {phrase}" + ("" if n == 1 else "s")


def table(headers: tuple[str, ...], rows: list[str]) -> str:
    return (
        '<div class="scroll"><table><thead><tr>'
        + "".join('<th scope="col">' + text(h) + "</th>" for h in headers)
        + "</tr></thead><tbody>"
        + "".join(rows)
        + "</tbody></table></div>"
    )


def row(cells: list[str]) -> str:
    return "<tr>" + "".join("<td>" + v + "</td>" for v in cells) + "</tr>"


def field(data: e.Record) -> str:
    label = '<span class="field">' + text(data["field"]) + "</span>"
    if "original" not in data:
        return label
    a, b = (
        text(json.dumps(data[k], separators=(",", ":"))) for k in ("original", "branch")
    )
    return label + "<br><code>" + a + " → " + b + "</code>"


def action(a: int | None, b: int | None) -> str:
    return " → ".join("—" if v is None else str(v) for v in (a, b))


def role_section(name: str, data: e.Record) -> str:
    counts = data["counts"]
    rows = data["rows"]
    diff = [
        r
        for r in rows
        if r["fields"] or r["old_action"] != r["new_action"] or r["state"] != "both"
    ]
    before = counts["original_calls"]
    after = counts["new_calls"]
    parts = [
        f'<section id="{text(name)}"><p class="kicker">Seat</p><h2>{text(name)}</h2><p>{count(counts["input_changes"], "changed input")} and {count(counts["action_changes"], "changed action")} across {count(counts["matched"], "comparable seat turn")}.</p>'
    ]
    parts.append(
        f'<p class="muted">Original: {count(before, "request")} (${text(data["original_usd"])}). Branch: {count(after, "new request")} (${text(data["branch_usd"])}).</p>'
    )
    out = []
    for r in diff:
        inputs = ", ".join(field(f) for f in r["fields"])
        label = inputs or ("Same input" if r["state"] == "both" else "No matching turn")
        origin = r["origin"]
        out.append(
            row(
                [
                    str(r["seat_turn"]),
                    label,
                    action(r["old_action"], r["new_action"]),
                    f'<span class="badge {text(origin)}">{text(LABELS[origin])}</span>',
                ]
            )
        )
    parts.append(
        table(
            ("Seat turn", "Input difference", "Action: original → branch", "Source"),
            out,
        )
        if out
        else '<p class="note">No private inputs or moves changed for this seat.</p>'
    )
    all_rows = []
    for r in rows:
        after_charge = r["branch_charge"]
        micro = after_charge["elapsed_us"] if after_charge else None
        cost = "$" + text(after_charge["usd"]) if after_charge else "—"
        timing = f"{micro / 1000:.1f} ms" if micro is not None else "—"
        all_rows.append(
            row(
                [
                    str(r["seat_turn"]),
                    action(r["old_game_turn"], r["new_game_turn"]),
                    action(r["old_action"], r["new_action"]),
                    text(LABELS[r["origin"]]),
                    cost,
                    timing,
                ]
            )
        )
    parts += [
        "<details><summary>All "
        + str(len(rows))
        + " seat turns and branch charges</summary>",
        table(
            (
                "Seat turn",
                "Game turn: original → branch",
                "Action",
                "Source",
                "Charge",
                "Provider time",
            ),
            all_rows,
        ),
        "</details></section>",
    ]
    return "".join(parts)


def render(report: e.Record) -> str:
    v = report["verified"]
    source = v["branch_sources"]
    paid = v["paid"]
    title = NAMES[v["game"]]
    profile = PROFILES[v["profile"]]
    roles = report["roles"]
    plan = v["move_changed"]
    grade = "same" if v["old_grade"] == v["new_grade"] else "different"
    privacy = (
        "This file includes changed private observation values."
        if report["include_values"]
        else "Observation values are omitted. Only changed field names are shown."
    )
    cards = (
        (paid["original"]["calls"], "Original model calls"),
        (
            source.get("recorded_response", 0) + source.get("recorded_prefix", 0),
            "Reused replies",
        ),
        (source["changed_action"], "Forced edits"),
        (paid["branch"]["calls"], "New model calls"),
    )
    parts = [
        '<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><meta http-equiv="Content-Security-Policy" content="default-src \'none\'; style-src \'unsafe-inline\'; base-uri \'none\'; form-action \'none\'"><title>'
        + text(title)
        + " · SeatLab trace</title><style>"
        + CSS
        + '</style></head><body><main><header><p class="kicker">SeatLab / verified decision replay</p><h1>'
        + text(title)
        + '</h1><p class="muted">'
        + text(profile)
        + " · seed "
        + str(v["seed"])
        + " · "
        + text(v["model"])
        + "</p>",
        f"<p>At game turn {plan['turn']}, replace <strong>{text(plan['seat'])}</strong>’s action <strong>{report['original_action']}</strong> with <strong>{plan['action']}</strong>. The native score is <strong>{'unchanged' if grade == 'same' else 'different'}</strong> ({v['old_grade']:.5g} → {v['new_grade']:.5g}).</p>",
        '<div class="cards">'
        + "".join(
            f'<div class="card"><b>{n}</b><span>{t}</span></div>' for n, t in cards
        )
        + "</div></header>",
    ]
    parts.append(
        '<nav aria-label="Report sections">'
        + "".join(f'<a href="#{text(r)}">{text(r)}</a>' for r in roles)
        + '<a href="#evidence">Evidence</a></nav>'
    )
    parts.extend(role_section(n, r) for n, r in roles.items())
    parts.extend(
        [
            '<section id="evidence"><p class="kicker">Evidence</p><h2>What this comparison establishes</h2><p>Both original seats used a model. On the branch, matching recorded replies were held fixed. A separate Harbor trial reproduced every branch move and both returns. This does not predict a new independent team.</p><p>'
            + text(privacy)
            + ' No prompts, provider tickets or credentials are included. This page has no scripts and makes no network requests.</p><p class="muted">Turn numbers start at zero. A dash means that the comparison has no matching turn or no new paid call.</p><details><summary>Receipt pins and native trial IDs</summary><dl>',
            *(
                f"<dt>{text(k)}</dt><dd><code>{text(h)}</code></dd>"
                for k, h in [
                    *report["pins"].items(),
                    ("Original trial", report["source_trial"]),
                    ("Confirmation trial", report["confirmation_trial"]),
                ]
            ),
            "</dl></details></section></main></body></html>",
        ]
    )
    return "".join(parts) + "\n"
