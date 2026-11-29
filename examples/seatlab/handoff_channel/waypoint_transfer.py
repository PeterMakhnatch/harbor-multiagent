import argparse
import json
import math
import sys
from collections import Counter, defaultdict
from hashlib import sha256
from pathlib import Path

from ... import native_evidence as e
from . import (
    aec_branch as br,
    aec_games as games,
    aec_receipt as native,
    aec_session as session,
    turn_diff,
    waypoint_panel as panel,
    waypoint_policy as policy,
)
from .farama_runtime.score import score

COHORT = "seatlab/waypoint-transfer/held-out/v1:"
COUNT = 256
TARGET = 90
FIXTURE = Path(__file__).parent / "fixtures" / "role-replication" / "waypoints.json"
PIN = "sha256:473b2b6813affcb57ade717a153e7ac283afa9fb570102c45e6c3c712902d31a"
type Bank = dict[tuple[str, str], Counter[int]]


class Unsupported(Exception):
    def __init__(self, role: str, prompt: str, votes: Counter[int] | None):
        self.reason = (
            "no prior model reply" if not votes else "observed replies disagree"
        )
        self.role = role
        self.prompt_sha256 = games.digest(prompt.encode())
        super().__init__(self.reason)


def catalog(doc: e.Record) -> Bank:
    found: Bank = defaultdict(Counter)
    for item in doc["teams"].values():
        rows = {r["game_turn"]: r for r in item["ledger"]["turns"]}
        seen = set()
        for d in turn_diff.decisions(item["native"]["episode"]):
            if d.global_turn not in rows:
                continue
            r = rows[d.global_turn]
            prompt = policy.query(e.strict_object(d.wire, "observed model seat"))
            if prompt is None:
                raise e.Invalid("charged request without a model-facing input")
            e.require(
                d.role == r["role"]
                and games.digest(prompt.encode()) == r["prompt_sha256"],
                "missing exact model input in paid archive",
            )
            seen.add(d.global_turn)
            found[d.role, prompt][policy.index(r["action"])] += 1
        e.require(seen == rows.keys(), "unreachable provider request")
    return found


def choose(bank: Bank, role: str, prompt: str) -> int:
    votes = bank.get((role, prompt))
    if not votes or len(votes) != 1:
        raise Unsupported(role, prompt, votes)
    return next(iter(votes))


def layout(seed: int, bank: Bank) -> e.Record:
    def act(pos: int, role: str, wire: bytes, legal: list[int]) -> tuple[int, str]:
        private = e.strict_object(wire, "new role input")
        return policy.move(private, lambda p: choose(bank, role, p)), games.digest(wire)

    try:
        episode, _ = session.episode(games.MPE, "message", seed, act)
    except Unsupported as err:
        return {
            "seed": seed,
            "status": "unidentified",
            "role": err.role,
            "prompt_sha256": err.prompt_sha256,
            "reason": err.reason,
        }
    grade = score({"game": games.MPE, "profile": "message", "seed": seed}, episode)
    term = grade["native_terminal"][policy.LISTENER]
    return {
        "seed": seed,
        "status": "identified",
        "goal": grade["within_target_radius"],
        "terminal_distance": math.sqrt(-term),
        "episode_sha256": grade["episode_sha256"],
    }


def seeds() -> tuple[int, ...]:
    worlds = tuple(
        int.from_bytes(sha256((COHORT + str(i)).encode()).digest()[:4], "big") % (2**31)
        for i in range(COUNT)
    )
    e.require(len(set(worlds)) == COUNT, "duplicate held-out world")
    return worlds


def run(path: Path, pin: str, baseline: Path) -> tuple[e.Record, list[e.Record]]:
    enrolled = panel.verify(path, pin, baseline)
    e.require(enrolled["gate"], "missing verified live results")
    doc = br.load(path, pin)
    bank = catalog(doc)
    worlds = seeds()
    e.require(
        not (set(worlds) & {c["seed"] for c in enrolled["worlds"]}),
        "held-out and live worlds overlap",
    )
    results = [layout(seed, bank) for seed in worlds]
    known = [v for v in results if v["status"] == "identified"]
    misses = [v for v in known if not v["goal"]]
    hits = len(known) - len(misses)
    satisfied = len(known) == COUNT and hits * 100 >= COUNT * TARGET
    tariff = {
        "cohort": COHORT,
        "n": COUNT,
        "threshold_percent": TARGET,
        "first_indices": [0, COUNT - 1],
        "seed_rule": "first 4 SHA-256 bytes, big-endian, modulo 2**31",
        "registered_input": pin,
        "policy_sha256": doc["registration"]["policy"],
        "require_all_prompts_exact_and_unanimous": True,
    }
    return {
        "registration": tariff,
        "registration_sha256": native.signature(tariff),
        "enrolled": COUNT,
        "identified": len(known),
        "unidentified": COUNT - len(known),
        "reached": hits,
        "missed": len(misses),
        "worst_identified": max(known, key=lambda v: v["terminal_distance"])
        if known
        else None,
        "first_missed": misses[0] if misses else None,
        "original_billable_answers": sum(sum(c.values()) for c in bank.values()),
        "distinct_model_inputs": len(bank),
        "conflicting_inputs": sum(len(v) > 1 for v in bank.values()),
        "new_model_calls": 0,
        "all_supported_and_at_least_90_percent": satisfied,
        "outcomes_sha256": native.signature({"cases": results}),
        "claim": "Frozen observed replies and deployed deterministic controller; not 256 fresh model teams.",
    }, results


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(
        description="Run a preregistered 256-layout stress test using only unambiguous exact private model inputs. An unseen or contradictory response produces no grade."
    )
    p.add_argument("--cases", action="store_true")
    p.add_argument("--require-gate", action="store_true")
    p.add_argument("--results", type=Path, default=FIXTURE)
    p.add_argument("--pin", default=PIN)
    a = p.parse_args(argv)
    try:
        report, rows = run(a.results, a.pin, a.results.parent / "panel.json")
        print(
            json.dumps(
                {"summary": report, "cases": rows} if a.cases else report,
                indent=2,
                allow_nan=False,
            )
        )
        return int(
            a.require_gate and not report["all_supported_and_at_least_90_percent"]
        )
    except (
        e.Invalid,
        e.Incomplete,
        OSError,
        ValueError,
        TypeError,
        KeyError,
        ImportError,
    ) as err:
        print(str(err), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
