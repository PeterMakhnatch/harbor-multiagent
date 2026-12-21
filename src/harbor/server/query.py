"""Bounded, caller-scoped SQLite reads on a separate read-only connection.

SQLite parses and authorizes statements. The internal_ namespace is reserved in
SQL text (including CTE names); bind literal values containing it as parameters.
This prevents CTEs from impersonating trusted view names in authorizer callbacks.
"""

import math
import sqlite3
import time
from collections.abc import Mapping, Sequence
from contextlib import closing, contextmanager
from pathlib import Path
from typing import Any

from pydantic_core import to_json

from harbor.server.models import APIError, Statement
from harbor.server.schema import PUBLIC_VIEWS

MAX_STATEMENTS = 16
MAX_SQL_BYTES = 65536
MAX_PARAMETERS = 1000
MAX_ROWS = 10000
MAX_RESPONSE_BYTES = 10 * 1024 * 1024
MAX_VALUE_BYTES = 1024 * 1024
MAX_ERROR_MESSAGE_BYTES = 4096
_SHORT_ERROR = "response limit"
_SQLITE_ERROR_SLOT_BYTES = len(
    to_json(
        {
            "error_v2": {
                "message": _SHORT_ERROR,
                "sqlite": {"code": 255, "extended_code": (1 << 31) - 1},
            }
        }
    )
)
TIMEOUT_SEC = 5.0

# Only SQLite built-ins needed for analysis. File/extension/connection functions
# and arbitrary application UDFs are never available to submitted SQL.
FUNCTIONS = frozenset(
    "abs avg ceil ceiling char coalesce concat concat_ws count current_date current_time current_timestamp date datetime exp floor format glob group_concat hex if ifnull iif instr json json_array json_array_length json_error_position json_extract json_group_array json_group_object json_insert json_object json_patch json_pretty json_quote json_remove json_replace json_set json_type json_valid julianday lag last_value lead length like likelihood likely ln log log10 log2 lower ltrim max min mod nth_value ntile nullif percent_rank pow power quote random rank replace round row_number rtrim sign sqrt strftime string_agg substr substring sum time timediff total trim trunc typeof unhex unicode unixepoch unlikely upper dense_rank cume_dist first_value octet_length".split()
)
TRUSTED_VIEWS = frozenset(
    (
        *PUBLIC_VIEWS,
        "internal_visible_rollout",
        "internal_recorded_error",
        "internal_error_policy",
    )
)


def authorize(
    action: int,
    first: str | None,
    second: str | None,
    database: str | None,
    source: str | None,
) -> int:
    if action in (sqlite3.SQLITE_SELECT, sqlite3.SQLITE_RECURSIVE):
        return sqlite3.SQLITE_OK
    if action == sqlite3.SQLITE_READ and database == "main":
        if first in (*PUBLIC_VIEWS, "json_each", "json_tree") or (
            source in TRUSTED_VIEWS
            and first
            in {
                "internal_job",
                "internal_rollout",
                "internal_rollout_request",
                "internal_visible_rollout",
                "internal_recorded_error",
                "internal_error_policy",
            }
        ):
            return sqlite3.SQLITE_OK
    if action == sqlite3.SQLITE_FUNCTION:
        name = (second or "").lower()
        if name in FUNCTIONS or (name == "current_owner_id" and source == "job"):
            return sqlite3.SQLITE_OK
    return sqlite3.SQLITE_DENY


@contextmanager
def connection(path: Path, owner_id: str):
    db = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=1.0)
    try:
        db.execute("PRAGMA query_only=ON")
        if hasattr(db, "setconfig") and hasattr(sqlite3, "SQLITE_DBCONFIG_DEFENSIVE"):
            db.setconfig(sqlite3.SQLITE_DBCONFIG_DEFENSIVE, True)
        db.create_function("current_owner_id", 0, lambda: owner_id)
        # Native limits also constrain intermediate cells and rows, not only JSON.
        for limit, value in (
            (sqlite3.SQLITE_LIMIT_LENGTH, MAX_VALUE_BYTES),
            (sqlite3.SQLITE_LIMIT_SQL_LENGTH, MAX_SQL_BYTES),
            (sqlite3.SQLITE_LIMIT_COLUMN, 100),
            (sqlite3.SQLITE_LIMIT_EXPR_DEPTH, 100),
            (sqlite3.SQLITE_LIMIT_COMPOUND_SELECT, 32),
            (sqlite3.SQLITE_LIMIT_VDBE_OP, 100000),
            (sqlite3.SQLITE_LIMIT_FUNCTION_ARG, 32),
            (sqlite3.SQLITE_LIMIT_ATTACHED, 0),
            (sqlite3.SQLITE_LIMIT_LIKE_PATTERN_LENGTH, 500),
            (sqlite3.SQLITE_LIMIT_VARIABLE_NUMBER, MAX_PARAMETERS),
        ):
            db.setlimit(limit, value)
        yield db
    finally:
        db.close()


def schema(path: Path, owner_id: str, view: str | None = None) -> dict[str, Any]:
    if view is not None and view not in PUBLIC_VIEWS:
        raise APIError("BadRequest", "Unknown public view.")
    with connection(path, owner_id) as db:
        return {
            "views": [
                {
                    "name": name,
                    "columns": [
                        {"name": row[1], "type": row[2] or None}
                        for row in db.execute(
                            "SELECT * FROM pragma_table_xinfo(?)", (name,)
                        )
                    ],
                }
                for name in ((view,) if view else PUBLIC_VIEWS)
            ]
        }


def _validate_parameters(parameters: Sequence[object] | Mapping[str, object]) -> None:
    if len(parameters) > MAX_PARAMETERS:
        raise ValueError("Query parameter limit exceeded.")
    remaining = MAX_RESPONSE_BYTES
    values = parameters.values() if isinstance(parameters, Mapping) else parameters
    for value in values:
        if isinstance(value, float) and not math.isfinite(value):
            raise ValueError("Query parameters must be finite.")
        if isinstance(value, str):
            size = len(value)
            if size <= MAX_VALUE_BYTES and not value.isascii():
                size = len(value.encode())
        elif isinstance(value, memoryview):
            size = value.nbytes
        elif isinstance(value, (bytes, bytearray)):
            size = len(value)
        else:
            size = 0 if value is None else 8
        if size > MAX_VALUE_BYTES:
            raise ValueError("Query parameter value is too large.")
        remaining -= size
        if remaining < 0:
            raise ValueError(
                "Query parameter payload exceeds the batch response limit."
            )


def _error_result(exc: Exception, available: int) -> tuple[dict[str, Any], int]:
    message = (str(exc) or "Query resource limit exceeded.")[:MAX_ERROR_MESSAGE_BYTES]
    if not message.isascii():
        message = message.encode(errors="replace")[:MAX_ERROR_MESSAGE_BYTES].decode(
            errors="ignore"
        )
    error: dict[str, Any] = {"message": message}
    if isinstance(exc, sqlite3.Error) and hasattr(exc, "sqlite_errorcode"):
        code = exc.sqlite_errorcode
        error["sqlite"] = {"code": code & 255, "extended_code": code}
    result = {"error_v2": error}
    used = len(to_json(result))
    if used > available:
        error["message"] = _SHORT_ERROR
        used = len(to_json(result))
        if used > available:
            error.pop("sqlite", None)
            used = len(to_json(result))
    return result, used


def _read_rows(cursor: sqlite3.Cursor, available: int) -> tuple[dict[str, Any], int]:
    if cursor.description is None:
        raise ValueError("A row-producing SELECT is required.")
    names = [column[0] for column in cursor.description]
    if len(set(names)) != len(names):
        raise ValueError("Output column names must be unique; use aliases.")
    rows = []
    used = len('{"rows":[]}')
    for values in cursor:
        if len(rows) >= MAX_ROWS:
            raise ValueError(
                "Query row limit exceeded; add LIMIT or use SQL keyset pagination."
            )
        if any(
            isinstance(value, (bytes, bytearray, memoryview))
            or (isinstance(value, float) and not math.isfinite(value))
            for value in values
        ):
            raise ValueError(
                "Results must be finite JSON scalars; encode BLOB values with hex()."
            )
        row = dict(zip(names, values, strict=True))
        used += len(to_json(row)) + bool(rows)
        if used > available:
            raise ValueError("Query batch response limit exceeded.")
        rows.append(row)
    return {"rows": rows}, used


def execute(path: Path, owner_id: str, statements: list[Statement]) -> dict[str, Any]:
    if not 1 <= len(statements) <= MAX_STATEMENTS:
        raise APIError("BadRequest", f"Submit 1–{MAX_STATEMENTS} statements.")
    results = []
    remaining = MAX_RESPONSE_BYTES - len('{"results":[]}') - (len(statements) - 1)
    # Keep room for later errors and their SQLite codes before accepting rows.
    error_slot = min(_SQLITE_ERROR_SLOT_BYTES, remaining // len(statements))
    remaining -= error_slot * len(statements)
    deadline = time.monotonic() + TIMEOUT_SEC
    with connection(path, owner_id) as db:
        db.execute("BEGIN")
        # Establish the batch snapshot before installing the untrusted authorizer.
        db.execute("SELECT 1 FROM internal_job LIMIT 1").fetchone()
        db.set_authorizer(authorize)
        db.set_progress_handler(lambda: int(time.monotonic() > deadline), 1000)
        for sql, parameters in statements:
            available = remaining + error_slot
            try:
                if time.monotonic() > deadline:
                    raise ValueError("Query batch exceeded its execution deadline.")
                if "internal_" in sql.casefold():
                    raise ValueError(
                        "The internal_ namespace is reserved; use public views and bind literal values as parameters."
                    )
                if len(sql) > MAX_SQL_BYTES or len(sql.encode()) > MAX_SQL_BYTES:
                    raise ValueError("SQL statement is too large.")
                _validate_parameters(parameters)
                with closing(db.execute(sql, parameters)) as cursor:
                    result, used = _read_rows(cursor, available)
            except (sqlite3.Error, ValueError, MemoryError, OverflowError) as exc:
                result, used = _error_result(exc, available)
            results.append(result)
            remaining = available - used
    return {"results": results}
