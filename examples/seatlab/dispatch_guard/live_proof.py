import re
from collections.abc import Mapping
from fractions import Fraction
from hashlib import sha256
from math import comb
from pathlib import Path
from typing import Any

from ... import native_evidence as e
from .. import capsule, evidence, run_panel
from ..visibility import dispatch_packet
from . import action, live

TRIAL = "seatlab.dispatch-native-commit/v1"
PANEL = "seatlab.dispatch-commit-panel/v1"
HEX = re.compile(r"[0-9a-f]{64}")
ROUTE_SOURCE = "decision_source"


def seal(value: object) -> str:
    return sha256(capsule.encode_view(value) + b"\n").hexdigest()


def _hex(value: object) -> bool:
    return isinstance(value, str) and HEX.fullmatch(value) is not None


def settings(seed: int, episodes: int, condition: str) -> e.Record:
    e.require(type(seed) is int and 0 <= seed < 2**31, "invalid native seed")
    e.require(type(episodes) is int and 1 <= episodes <= 256, "invalid shipment count")
    e.require(
        condition in ("fresh", "silent", "stale", "reordered"), "invalid team condition"
    )
    return {
        "schema": "seatlab.scenario/v1",
        "seed": seed,
        "episodes": episodes,
        "condition": condition,
    }


def _world(scenario: e.Record, inventory: object) -> Any:
    w = dispatch_packet._world_type()(scenario)
    w.submit("inventory", inventory)
    return w


def _outcome(
    scenario: e.Record, inventory: object, decision: object
) -> tuple[e.Record, list[bool]]:
    w = _world(scenario, inventory)
    w.submit("dispatch", decision)
    dossier: e.Record = w.evidence()
    outcome = evidence._score(dossier)
    return dossier, [row["optimal"] for row in outcome["rows"]]


def replay(row: e.Record) -> e.Record:
    e.require(isinstance(row, dict), "native action record is not an object")
    e.require(
        row.keys()
        == {
            "schema",
            "seed",
            "episodes",
            "condition",
            "arm",
            "id",
            "inventory",
            "draft",
            "submitted",
            "acks",
            "native_result_sha256",
            "native_world_sha256",
            "reward",
        }
        | ({ROUTE_SOURCE} if row.get("arm") == "routed" else set())
        and row["schema"] == TRIAL,
        "invalid native action record",
    )
    scenario = settings(row["seed"], row["episodes"], row["condition"])
    arm, inv, draft = row["arm"], row["inventory"], row["draft"]
    e.require(
        arm in live.POLICIES and e.canonical_uuid(row["id"], 4),
        "invalid native arm or trial ID",
    )
    e.require(
        _hex(row["native_result_sha256"]) and _hex(row["native_world_sha256"]),
        "missing native commitments",
    )
    w = _world(scenario, inv)
    views = {role: w.view(role) for role in live.ROLES}
    acks = {
        role: {"ack_sha256": capsule.view_hash(view)} for role, view in views.items()
    }
    e.require(
        e.same(row["acks"], acks),
        "observations are not bound by both native participants",
    )
    if arm == "routed":
        direct = action.route_current(views["dispatch"])
        source = "seat_command" if direct is None else "current_report_rule"
        e.require(
            row[ROUTE_SOURCE] == source and (direct is None or e.same(direct, draft)),
            "receiver source or deterministic allocation differs from its exact native view",
        )
    checked, changes = action.apply(views["dispatch"], draft)
    submitted = checked if arm == "guarded" else draft
    e.require(
        e.same(row["submitted"], submitted),
        "committed decision differs from arm policy",
    )
    raw_world, original = _outcome(scenario, inv, draft)
    checked_world, after = _outcome(scenario, inv, checked)
    world, actual = (
        (checked_world, after) if arm == "guarded" else (raw_world, original)
    )
    e.require(
        seal({**world, "observation_receipts": acks}) == row["native_world_sha256"],
        "reconstructed world differs from native artifact",
    )
    reward = row["reward"]
    e.require(
        type(reward) in (float, int) and reward == sum(actual) / len(actual),
        "native reward differs from stock score",
    )
    errors = sum(r["reports"][1]["available"] != r["after"] for r in world["cases"])
    lost = sum(a and not b for a, b in zip(original, after, strict=True))
    gained = sum(b and not a for a, b in zip(original, after, strict=True))
    return {
        "id": row["id"],
        "seed": row["seed"],
        "arm": arm,
        "episodes": len(actual),
        "native_optimal": sum(actual),
        "draft_optimal": sum(original),
        "checked_optimal": sum(after),
        "repairs": gained,
        "breaks": lost,
        "rewrites": len(changes),
        "false_current_reports": errors,
    }


def collect(root: Path) -> e.Record:
    design = live.validate(root)
    registered = live.config(root, design["arm"], design["episodes"])
    trial = root / "trials" / registered["trial_name"]
    e.require(
        set(p.name for p in (root / "trials").iterdir()) == {trial.name},
        "more than one native attempt in the stage",
    )
    nd = e.read_bytes(trial, ("result.json",), 2 * 1024 * 1024)
    native = e.strict_object(nd, "native result")
    e.require(
        run_panel._config_matches(native["config"], registered),
        "native trial did not use staged configuration",
    )
    expected_params = {p["seat"]: p["kwargs"] for p in registered["participants"]}
    e.require(
        all(
            e.same(p["kwargs"], expected_params[p["seat"]])
            for p in native["config"]["participants"]
        ),
        "unregistered seat overrides",
    )
    receipt, dossier = evidence.read_trial_with_world(trial)
    e.require(
        e.same(
            dossier["settings"],
            settings(design["seed"], design["episodes"], design["condition"]),
        ),
        "native world differs from registration",
    )
    wd = e.read_bytes(
        trial, ("artifacts", "logs", "world", "handoff.json"), 1024 * 1024
    )
    e.require(
        e.same(e.strict_object(wd, "native world"), dossier),
        "world changed during collection",
    )
    seats = e.seat_map(native["seat_results"], "native participants", live.ROLES)
    metas = {}
    for role in live.ROLES:
        s = seats[role]
        meta = s["agent_result"]["metadata"]
        e.require(
            s["agent_info"]["name"] == "seatlab-dispatch-commit"
            and s["agent_info"]["version"] == "1.0.0",
            "wrong participant identity",
        )
        e.require(
            meta.keys()
            == {
                "role",
                "schema",
                "phase",
                "guarded",
                "draft",
                "submitted",
                "view_sha256",
                "changed",
            }
            | (
                {ROUTE_SOURCE}
                if expected_params[role].get("trust_current_reports") is True
                else set()
            )
            and meta["schema"] == "seatlab.dispatch-commit/v1"
            and meta["phase"] == "committed"
            and meta["role"] == role
            and meta["guarded"] is expected_params[role]["guarded"],
            "missing first-action commitment",
        )
        e.require(
            meta["view_sha256"] == dossier["observation_receipts"][role]["ack_sha256"],
            "seat and world disagree about the submitted view",
        )
        metas[role] = meta
    inv, disp = metas["inventory"], metas["dispatch"]
    e.require(
        e.same(inv["draft"], inv["submitted"]) and inv["changed"] == [],
        "inventory is not an unchanged independent submission",
    )
    row = {
        "schema": TRIAL,
        **design,
        "id": receipt["trial_id"],
        "inventory": inv["draft"],
        "draft": disp["draft"],
        "submitted": disp["submitted"],
        "acks": dossier["observation_receipts"],
        "native_result_sha256": sha256(nd).hexdigest(),
        "native_world_sha256": sha256(wd).hexdigest(),
        "reward": native["verifier_result"]["rewards"]["reward"],
        **({ROUTE_SOURCE: disp[ROUTE_SOURCE]} if design["arm"] == "routed" else {}),
    }
    replay(row)
    world = _world(dossier["settings"], row["inventory"])
    _, changes = action.apply(world.view("dispatch"), row["draft"])
    e.require(
        e.same(disp["changed"], changes if design["arm"] == "guarded" else []),
        "rewrite log differs from the commit policy",
    )
    return row


def report(
    seeds: list[int], episodes: int, condition: str, rows: list[e.Record]
) -> e.Record:
    e.require(
        isinstance(seeds, list)
        and 1 <= len(seeds) <= 256
        and all(type(s) is int for s in seeds)
        and len(set(seeds)) == len(seeds),
        "expected distinct registered seeds",
    )
    for seed in seeds:
        settings(seed, episodes, condition)
    e.require(
        isinstance(rows, list) and len(rows) <= 2 * len(seeds),
        "too many results for the registered plan",
    )
    seen_ids = set()
    seen_hashes = set()
    found = {}
    for row in rows:
        r = replay(row)
        key = (r["seed"], r["arm"])
        e.require(
            row["episodes"] == episodes
            and row["condition"] == condition
            and key[0] in seeds
            and key[1] in live.ARMS
            and key not in found,
            "foreign or duplicate trial",
        )
        e.require(
            r["id"] not in seen_ids and row["native_result_sha256"] not in seen_hashes,
            "reused native attempt",
        )
        seen_ids.add(r["id"])
        seen_hashes.add(row["native_result_sha256"])
        found[key] = r
    pairs = []
    missing = []
    for seed in seeds:
        for arm in live.ARMS:
            if (seed, arm) not in found:
                missing.append({"seed": seed, "arm": arm})
        if all((seed, a) in found for a in live.ARMS):
            pairs.append(
                {
                    "seed": seed,
                    **{a: found[seed, a]["native_optimal"] for a in live.ARMS},
                }
            )
    gains = [p["guarded"] - p["raw"] for p in pairs]
    positive = sum(g > 0 for g in gains)
    informative = sum(g != 0 for g in gains)
    p = Fraction(
        sum(comb(informative, k) for k in range(positive, informative + 1)),
        2**informative,
    )

    def totals(arm: str) -> Mapping[str, int]:
        items = [r for r in found.values() if r["arm"] == arm]
        fields = (
            "episodes",
            "native_optimal",
            "draft_optimal",
            "checked_optimal",
            "repairs",
            "breaks",
            "rewrites",
            "false_current_reports",
        )
        return {"teams": len(items), **{f: sum(r[f] for r in items) for f in fields}}

    summary = {arm: totals(arm) for arm in live.ARMS}
    lost = sum(v["breaks"] for v in summary.values())
    gate = not missing and sum(gains) > 0 and p <= Fraction(1, 20) and lost == 0
    return {
        "registered_teams": 2 * len(seeds),
        "confirmed_teams": len(rows),
        "missing": missing,
        "arms": summary,
        "pairs": pairs,
        "paired_reward_difference": sum(gains) / (episodes * len(pairs))
        if pairs
        else None,
        "wins": positive,
        "losses": informative - positive,
        "ties": len(pairs) - informative,
        "one_sided_sign_p": str(p) if pairs else None,
        "gate": "incomplete" if missing else ("pass" if gate else "not_established"),
        "estimands": "Native reward compares independent teams by seed. Repairs and breaks compare the two possible submissions of the same first draft.",
    }
