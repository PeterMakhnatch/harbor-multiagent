from dataclasses import dataclass
from typing import Any, TypeGuard

BAYS = ("A", "B", "C", "D")
BAY_SET = frozenset(BAYS)


def _record(value: object) -> TypeGuard[dict[str, Any]]:
    return isinstance(value, dict) and all(isinstance(k, str) for k in value)


def _pair(value: object) -> tuple[str, str]:
    if not isinstance(value, list) or len(value) != 2:
        raise ValueError("expected two reported bays")
    first, second = value
    if (
        type(first) is not str
        or type(second) is not str
        or first == second
        or first not in BAY_SET
        or second not in BAY_SET
    ):
        raise ValueError("expected two distinct reported bays")
    return first, second


@dataclass(frozen=True, slots=True)
class Shipment:
    episode: int
    favorite: str
    revision: int
    reported: tuple[str, ...]
    best_reported: str | None

    def choose(self, draft: str, *, include_older: bool = False) -> str:
        if draft not in BAY_SET:
            raise ValueError("invalid proposed bay")
        if (
            (self.revision != 2 and not include_older)
            or self.best_reported is None
            or draft in self.reported
        ):
            return draft
        return self.best_reported


def _shipment(row: object, n: int) -> Shipment:
    if not _record(row) or row.keys() != {
        "id",
        "utilities",
        "messages",
        "pooled_available",
    }:
        raise ValueError("expected only the native dispatch view fields")
    episode, ranks, messages = row["id"], row["utilities"], row["messages"]
    if (
        type(episode) is not int
        or not 0 <= episode < n
        or not _record(ranks)
        or ranks.keys() != BAY_SET
        or any(type(v) is not int for v in ranks.values())
        or set(ranks.values()) != {1, 2, 3, 4}
    ):
        raise ValueError("invalid native shipment ID or utility ranking")
    if not isinstance(messages, list) or len(messages) > 2:
        raise ValueError("expected at most two visible reports")
    if row["pooled_available"] is not None:
        _pair(row["pooled_available"])
        if messages:
            raise ValueError("a pooled view cannot contain peer reports")
    reports: dict[int, tuple[str, str]] = {}
    for item in messages:
        if not _record(item) or item.keys() != {"revision", "available"}:
            raise ValueError("invalid visible report fields")
        revision = item["revision"]
        if type(revision) is not int or revision not in (1, 2) or revision in reports:
            raise ValueError("invalid or repeated report revision")
        reports[revision] = _pair(item["available"])
    latest = max(reports, default=0)
    available = reports.get(latest, ())
    return Shipment(
        episode,
        max(BAYS, key=ranks.__getitem__),
        latest,
        available,
        max(available, key=ranks.__getitem__) if available else None,
    )


def observe(view: object) -> dict[int, Shipment]:
    if (
        not _record(view)
        or view.keys() not in ({"role", "cases"}, {"role", "condition", "cases"})
        or view["role"] != "dispatch"
    ):
        raise ValueError("expected a dispatch role view, not a world dossier")
    if "condition" in view and view["condition"] not in (
        "fresh",
        "stale",
        "silent",
        "pooled",
        "reordered",
    ):
        raise ValueError("unexpected native condition")
    cases = view["cases"]
    if not isinstance(cases, list) or not 1 <= len(cases) <= 256:
        raise ValueError("expected 1 to 256 visible cases")
    batch = {}
    for raw in cases:
        item = _shipment(raw, len(cases))
        if item.episode in batch:
            raise ValueError("duplicate shipment ID")
        batch[item.episode] = item
    return batch


def route_current(view: object) -> dict[str, Any] | None:
    batch = observe(view)
    if any(row.revision != 2 or row.best_reported is None for row in batch.values()):
        return None
    return {"rows": [{"id": i, "bay": batch[i].best_reported} for i in sorted(batch)]}


def apply(view: object, draft: object) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    batch = observe(view)
    if (
        not _record(draft)
        or draft.keys() != {"rows"}
        or not isinstance(draft["rows"], list)
        or len(draft["rows"]) != len(batch)
    ):
        raise ValueError("expected one draft allocation per visible shipment")
    seen: set[int] = set()
    submitted, changed = [], []
    for row in draft["rows"]:
        if not _record(row) or row.keys() != {"id", "bay"}:
            raise ValueError("invalid draft allocation fields")
        i, bay = row["id"], row["bay"]
        if (
            type(i) is not int
            or i not in batch
            or i in seen
            or type(bay) is not str
            or bay not in BAY_SET
        ):
            raise ValueError("invalid or repeated draft allocation")
        guard = batch[i]
        new = guard.choose(bay)
        submitted.append({"id": i, "bay": new})
        if new != bay:
            changed.append(
                {"id": i, "revision": guard.revision, "from": bay, "to": new}
            )
        seen.add(i)
    return {"rows": submitted}, changed
