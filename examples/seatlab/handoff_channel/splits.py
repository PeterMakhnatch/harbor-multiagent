import json
from collections import Counter
from hashlib import sha256
from itertools import combinations, permutations
from pathlib import Path

from ... import native_evidence as evidence
from ...native_evidence import Record
from .holdout import Fit, bounds
from .limits import MAX_ROWS, MAX_SYMBOLS, Panel
from .panel import Study, packet

SCHEMA = "seatlab.one-way-channel-split/v1"


def load(path: Path, panel: Panel) -> frozenset[str]:
    raw = evidence.read_bytes(path.parent, (path.name,), 2 * 1024 * 1024)
    obj = evidence.strict_object(raw, "one-way channel split")
    if obj.keys() != {"schema", "train", "holdout"} or obj["schema"] != SCHEMA:
        raise ValueError("expected named train and holdout worlds")
    for name in ("train", "holdout"):
        side = obj[name]
        if (
            not isinstance(side, list)
            or not 1 <= len(side) <= MAX_ROWS
            or any(type(v) is not str for v in side)
            or len(set(side)) != len(side)
        ):
            raise ValueError("invalid or duplicate split world")
    train, holdout = frozenset(obj["train"]), frozenset(obj["holdout"])
    if train & holdout or train | holdout != {c.label for c in panel.cases}:
        raise ValueError("split must assign every panel world exactly once")
    return train


def native(study: Study, task: str, variant: str) -> frozenset[str]:
    if task not in ("supply", "dispatch") or variant not in ("shortcut", "balanced"):
        raise ValueError(
            "choose a native split for supply or dispatch, or give a split file"
        )
    chosen = []
    for c in study.panel.cases:
        src, dst = json.loads(c.sender), json.loads(c.receiver)
        if task == "supply":
            if src["initial"] == src["latest"]:
                raise ValueError("use --revised-only for native Supply splits")
            lanes = tuple(dst["lanes"])
            layouts = tuple(permutations(sorted(lanes)))
            parity = layouts.index(lanes) % 2
            alternatives = sorted(v for v in lanes if v != src["initial"])
            keep = parity == (
                alternatives.index(src["latest"]) if variant == "shortcut" else 0
            )
        else:
            available = src["cases"][0]["reports"][1]["available"]
            utilities = dst["cases"][0]["utilities"]
            rank = sorted(utilities, key=utilities.__getitem__, reverse=True)
            positions = sorted(rank.index(b) for b in available)
            odd = sum(x > y for x, y in combinations(rank, 2)) % 2
            keep = (
                positions[0] == 0
                if variant == "shortcut"
                else (positions[1] == positions[0] + 1) != bool(odd)
            )
        if keep:
            chosen.append(c.label)
    return frozenset(chosen)


def _counts(panel: Panel, name: str) -> Counter[bytes | tuple[bytes, bytes]]:
    result: Counter[bytes | tuple[bytes, bytes]] = Counter()
    for c in panel.cases:
        key = (c.sender, c.receiver) if name == "pair" else getattr(c, name)
        result[key] += c.weight
    return result


def _overlap(train: Panel, test: Panel) -> Record:
    result = {}
    for name in ("sender", "receiver", "pair"):
        a, b = _counts(train, name), _counts(test, name)
        result[name] = {
            "train_views": len(a),
            "holdout_views": len(b),
            "shared_views": len(a.keys() & b.keys()),
            "same_weight_distribution": all(
                a[k] * test.weight == b[k] * train.weight for k in a.keys() | b.keys()
            ),
        }
    return result


def _first_failure(test: Panel, fit: Fit, study: Study) -> Record | None:
    for c in test.cases:
        action = fit.low.choose(c.receiver, fit.low.send[c.sender])
        if c.wins[action] or not any(c.wins):
            continue
        high = fit.high.choose(c.receiver, fit.high.send[c.sender])
        return {
            "world": c.label,
            "least_holdout_policy_action": study.actions[action],
            "most_holdout_policy_action": study.actions[high],
            "winning_actions": [
                a for a, v in zip(study.actions, c.wins, strict=True) if v
            ],
        }
    return None


def _side(panel: Panel) -> Record:
    receiver = panel.best(1).score
    joint = panel.joint().score
    return {
        "worlds": len(panel.cases),
        "weight": panel.weight,
        "receiver_only": receiver,
        "both_views": joint,
        "requires_communication": receiver < joint == panel.weight,
    }


def diagnose(study: Study, training: frozenset[str], sizes: tuple[int, ...]) -> Record:
    if not sizes or len(sizes) > MAX_SYMBOLS or len(set(sizes)) != len(sizes):
        raise ValueError("give unique channel sizes")
    p = study.panel
    train = Panel([c for c in p.cases if c.label in training])
    test = Panel([c for c in p.cases if c.label not in training])
    a, b = _side(train), _side(test)
    reports = {}
    for k in sizes:
        fit = bounds(p, training, k)
        for rule in (fit.low, fit.high):
            study.check(rule)
            if (
                sum(
                    c.weight * c.wins[rule.choose(c.receiver, rule.send[c.sender])]
                    for c in train.cases
                )
                != fit.train
            ):
                raise ValueError("witness does not attain its training score")
        reports[str(k)] = {
            "best_train": fit.train,
            "holdout_at_best_train": [
                fit.low.score - fit.train,
                fit.high.score - fit.train,
            ],
            "best_holdout_if_refit": test.best(k).score,
            "first_holdout_failure": _first_failure(test, fit, study),
        }
    split = {
        "schema": SCHEMA,
        "train": sorted(training),
        "holdout": sorted(c.label for c in test.cases),
    }
    return {
        "schema": "seatlab.one-way-channel-transfer/v1",
        "split_sha256": sha256(packet(split)).hexdigest(),
        "split": split,
        "train": a,
        "holdout": b,
        "overlap": _overlap(train, test),
        "by_symbols": reports,
        "both_halves_require_communication": a["requires_communication"]
        and b["requires_communication"],
        "native_witness_rewards_checked": study.native_rewards is not None,
    }
