import json
from hashlib import sha256

from ...native_evidence import Record, require, same, seat_map
from ..visibility import deepseek
from .registration import DIRECT_CLASSES, DIRECT_PREFIX, ROLES
from .tasklib import supply


def _usage(record: Record) -> tuple[int, int, int] | None:
    input_tokens = record.get("n_input_tokens")
    cache_tokens = record.get("n_cache_tokens")
    output_tokens = record.get("n_output_tokens")
    if (
        type(input_tokens) is int
        and type(cache_tokens) is int
        and type(output_tokens) is int
        and 0 <= cache_tokens <= input_tokens
        and input_tokens > 0
        and output_tokens > 0
    ):
        return input_tokens, cache_tokens, output_tokens
    return None


def _context(seat: Record, role: str) -> Record | None:
    context = seat.get("agent_result")
    if type(context) is not dict:
        return None
    metadata = context.get("metadata")
    if (
        type(metadata) is not dict
        or metadata.get("phase") != "submitted"
        or metadata.get("role") != role
        or metadata.get("published_revision") != deepseek.REVISION
        or type(metadata.get("view_sha256")) is not str
    ):
        return None
    try:
        served = deepseek._served_model(metadata.get("served_model"))
    except deepseek.SeatUnavailable:
        return None
    usage = _usage(context)
    if usage is None:
        return None
    by_model = context.get("model_usage")
    if (
        type(by_model) is not dict
        or set(by_model) != {served}
        or type(by_model[served]) is not dict
        or _usage(by_model[served]) != usage
    ):
        return None
    return metadata


def _check_view(metadata: Record, view: Record, role: str) -> None:
    payload = json.dumps(
        view, ensure_ascii=False, separators=(",", ":"), allow_nan=False
    ).encode()
    require(
        metadata["view_sha256"] == sha256(payload).hexdigest(),
        f"direct {role} view differs from case or dispatch",
    )


def complete(team: dict[str, Record], result: Record, receipt: Record) -> bool:
    direct = [
        role
        for role in ROLES
        if team[role].get("import_path")
        in tuple(DIRECT_PREFIX + name for name in DIRECT_CLASSES[role])
    ]
    if not direct:
        return True
    seats = seat_map(result["seat_results"], "native seat results", ROLES)
    round_ = supply.Round(receipt["case"])
    accepted = set()
    for role in direct:
        metadata = _context(seats[role], role)
        if metadata is None:
            continue
        action = metadata.get("action")
        if type(action) is not dict:
            continue
        view = round_.view(role)
        try:
            if role == "orders" and set(action) == {"message"}:
                round_.send(action["message"])
            elif role == "routes" and set(action) == {"lane", "release_tick"}:
                round_.route(action["lane"], action["release_tick"])
            else:
                continue
        except ValueError:
            continue
        if role == "orders" or "orders" in accepted:
            _check_view(metadata, view, role)
        if role == "routes":
            require(
                same(list(round_.request()), receipt["request"]),
                "direct receiver action contradicts native world route",
            )
        accepted.add(role)
    return accepted == set(direct)
