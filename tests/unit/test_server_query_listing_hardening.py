import base64
import json
import sqlite3
from array import array
from contextlib import closing, contextmanager

import pytest

from harbor.server import listing, query
from harbor.server.models import (
    APIError,
    JobFilters,
    ListJobsRequest,
    QueryResponse,
    Statement,
)


@pytest.fixture
def database(tmp_path):
    path = tmp_path / "query.sqlite3"
    with closing(sqlite3.connect(path)) as db:
        db.executescript(
            "CREATE TABLE internal_job (seq INTEGER PRIMARY KEY, id TEXT, name TEXT, owner_id TEXT, state TEXT);"
            "INSERT INTO internal_job VALUES (1, '1', 'first', 'local', 'queued'), (2, '2', 'second', 'local', 'queued');"
        )
    return path


def jobs_page(db, request):
    return listing.page(db, "internal_job", request, "local", ("id",))


@pytest.fixture
def listing_cursor(database):
    with closing(sqlite3.connect(database)) as db:
        db.row_factory = sqlite3.Row
        request = ListJobsRequest(sort="name", page_size=1)
        token = jobs_page(db, request).next_page_token
        assert token
        yield db, request, token


@pytest.mark.parametrize(
    "case", ["oversized", "non-base64", "excess-padding", "not-object", "deeply-nested"]
)
def test_invalid_page_token_encoding(listing_cursor, case):
    db, request, token = listing_cursor
    if case == "oversized":
        raw = base64.urlsafe_b64decode(token).ljust(3073, b" ")
        invalid = base64.urlsafe_b64encode(raw).decode()
    elif case == "non-base64":
        invalid = token[:4] + "!" + token[4:]
    elif case == "excess-padding":
        invalid = token + "==="
    elif case == "not-object":
        invalid = base64.urlsafe_b64encode(b"null").decode()
    else:
        raw = b"[" * 1200 + b"0" + b"]" * 1200
        invalid = base64.urlsafe_b64encode(raw).decode()
    with pytest.raises(APIError) as exc:
        jobs_page(db, request.model_copy(update={"page_token": invalid}))
    assert exc.value.code == "InvalidPageToken"
    assert exc.value.status_code == 400


@pytest.mark.parametrize(
    "change",
    [
        {"extra": 1},
        {"scope": 0},
        {"after": {"value": "a", "seq": 1}},
        {"after": ["a"]},
        {"after": ["a", 1 << 63]},
        {"after": [1 << 63, 1]},
        {"after": [-(1 << 63) - 1, 1]},
    ],
)
def test_invalid_page_token_fields(listing_cursor, change):
    db, request, token = listing_cursor
    data = json.loads(base64.urlsafe_b64decode(token))
    invalid = base64.urlsafe_b64encode(json.dumps(data | change).encode()).decode()
    with pytest.raises(APIError) as exc:
        jobs_page(db, request.model_copy(update={"page_token": invalid}))
    assert exc.value.code == "InvalidPageToken"
    assert exc.value.status_code == 400


@pytest.mark.parametrize("limit", [True, False, 0, -1, 1.5, "1", None])
def test_filter_values_rejects_invalid_limits(database, limit):
    with closing(sqlite3.connect(database)) as db, pytest.raises(APIError) as exc:
        listing.filter_values(db, "internal_job", JobFilters(), "local", limit, "state")
    assert exc.value.code == "BadRequest"
    assert exc.value.status_code == 400


@pytest.fixture
def observe_queries(monkeypatch):
    original_connection = query.connection

    def observe(*sql_statements, row_factory=None):
        executed = []

        @contextmanager
        def instrumented(path, owner):
            with original_connection(path, owner) as db:
                if row_factory is not None:
                    db.row_factory = row_factory
                cursors = []

                def assert_closed():
                    for cursor in cursors:
                        with pytest.raises(
                            sqlite3.ProgrammingError, match="closed cursor"
                        ):
                            cursor.fetchone()

                class ObservedConnection:
                    def __getattr__(self, name):
                        return getattr(db, name)

                    def execute(self, sql, *args, **kwargs):
                        if sql not in sql_statements:
                            return db.execute(sql, *args, **kwargs)
                        assert_closed()
                        executed.append(sql)
                        cursor = db.execute(sql, *args, **kwargs)
                        cursors.append(cursor)
                        return cursor

                yield ObservedConnection()
                assert_closed()

        monkeypatch.setattr(query, "connection", instrumented)
        return executed

    return observe


def assert_error(result):
    assert "rows" not in result
    assert isinstance(result["error_v2"]["message"], str)
    return result["error_v2"]


@pytest.mark.parametrize(
    "container", [tuple, list, dict], ids=["tuple", "list", "mapping"]
)
@pytest.mark.parametrize(
    "values",
    [
        pytest.param([None] * 1001, id="count"),
        pytest.param([float("nan")], id="nan"),
        pytest.param([float("inf")], id="inf"),
        pytest.param([float("-inf")], id="negative-inf"),
        pytest.param(["é" * 129], id="utf8"),
        pytest.param([b"x" * 257], id="bytes"),
        pytest.param([bytearray(257)], id="bytearray"),
        pytest.param([memoryview(array("I", [0] * 65))], id="memoryview"),
        pytest.param(["x" * 220] * 5, id="total"),
    ],
)
def test_parameters_rejected_before_execution(
    database, monkeypatch, observe_queries, container, values
):
    monkeypatch.setattr(query, "MAX_VALUE_BYTES", 256)
    monkeypatch.setattr(query, "MAX_RESPONSE_BYTES", 1024)
    if container is dict:
        parameters = {f"p{i}": value for i, value in enumerate(values)}
        sql = "SELECT typeof(:p0) AS kind"
    else:
        parameters = container(values)
        sql = f"SELECT typeof(?{len(values)}) AS kind"
    valid_sql = "SELECT ? AS ok"
    executed = observe_queries(sql, valid_sql)
    results = query.execute(
        database, "local", [Statement(sql, parameters), Statement(valid_sql, (1,))]
    )["results"]
    assert len(results) == 2
    assert_error(results[0])
    assert results[1] == {"rows": [{"ok": 1}]}
    assert executed == [valid_sql]


def test_parameters_at_the_byte_limits_remain_valid(database, monkeypatch):
    monkeypatch.setattr(query, "MAX_VALUE_BYTES", 256)
    monkeypatch.setattr(query, "MAX_RESPONSE_BYTES", 512)
    statement = Statement(
        "SELECT length(?) AS a, length(?) AS b", ("é" * 128, bytes(256))
    )
    result = query.execute(database, "local", [statement])["results"]
    assert result == [{"rows": [{"a": 128, "b": 256}]}]


@pytest.mark.parametrize("case", ["rows", "response", "success"])
def test_cursor_closed_before_next_statement(
    database, monkeypatch, observe_queries, case
):
    if case == "rows":
        monkeypatch.setattr(query, "MAX_ROWS", 1)
        sql = "SELECT 1 AS n UNION ALL SELECT 2 UNION ALL SELECT 3"
    elif case == "response":
        monkeypatch.setattr(query, "MAX_RESPONSE_BYTES", 512)
        sql = "SELECT format('%600s', 'x') AS large UNION ALL SELECT 'small'"
    else:
        sql = "SELECT 1 AS n"
    next_sql = "SELECT 2 AS ok"
    executed = observe_queries(sql, next_sql)
    results = query.execute(
        database, "local", [Statement(sql, ()), Statement(next_sql, ())]
    )["results"]
    assert executed == [sql, next_sql]
    assert len(results) == 2
    if case == "success":
        assert results[0] == {"rows": [{"n": 1}]}
    else:
        error = assert_error(results[0])
        limit = "row limit" if case == "rows" else "response limit"
        assert limit in error["message"]
    assert results[1] == {"rows": [{"ok": 2}]}


@pytest.mark.parametrize("blob_type", [bytes, bytearray, memoryview])
def test_blob_results_rejected_and_cursor_closed(database, observe_queries, blob_type):
    def row_factory(cursor, row):
        if cursor.description[0][0] == "blob":
            return (blob_type(row[0]),)
        return row

    sql = "SELECT x'01' AS blob UNION ALL SELECT x'02'"
    next_sql = "SELECT 2 AS ok"
    executed = observe_queries(sql, next_sql, row_factory=row_factory)
    results = query.execute(
        database, "local", [Statement(sql, ()), Statement(next_sql, ())]
    )["results"]
    assert executed == [sql, next_sql]
    assert len(results) == 2
    assert "BLOB" in assert_error(results[0])["message"]
    assert results[1] == {"rows": [{"ok": 2}]}


def test_error_message_is_bounded_in_utf8_bytes(database):
    sql = "SELECT missing_" + "é" * 2200
    results = query.execute(
        database, "local", [Statement(sql, ()), Statement("SELECT 1 AS ok", ())]
    )["results"]
    assert len(results) == 2
    error = assert_error(results[0])
    assert 0 < len(error["message"].encode()) <= 4096
    assert error["sqlite"]["code"] == sqlite3.SQLITE_ERROR
    assert results[1] == {"rows": [{"ok": 1}]}


def response_bytes(response):
    return len(QueryResponse.model_validate(response).model_dump_json().encode())


def test_escaped_sqlite_error_fits_wire_budget(database, monkeypatch):
    monkeypatch.setattr(query, "MAX_RESPONSE_BYTES", 180)
    sql = "SELECT [missing" + "\\" * 80 + "]"
    response = query.execute(database, "local", [Statement(sql, ())])
    error = assert_error(response["results"][0])
    assert error["sqlite"]["code"] == sqlite3.SQLITE_ERROR
    assert response_bytes(response) <= 180


def test_error_entries_reduce_remaining_response_budget(database, monkeypatch):
    budget = 900
    monkeypatch.setattr(query, "MAX_RESPONSE_BYTES", budget)
    invalid = Statement("SELECT missing_" + "a" * 150, ())
    large_row = Statement("SELECT ? AS large", ("x" * 700,))
    alone = query.execute(database, "local", [large_row])
    assert len(alone["results"][0]["rows"][0]["large"]) == 700
    response = query.execute(database, "local", [invalid, invalid, invalid, large_row])
    assert len(response["results"]) == 4
    for result in response["results"][:3]:
        assert assert_error(result)["sqlite"]["code"] == sqlite3.SQLITE_ERROR
    assert_error(response["results"][3])
    assert response_bytes(response) <= budget


def test_near_full_rows_leave_room_for_subsequent_error(database, monkeypatch):
    budget = 640
    monkeypatch.setattr(query, "MAX_RESPONSE_BYTES", budget)
    row = Statement("SELECT ? AS large", ("x" * 440,))
    invalid = Statement("SELECT missing_" + "a" * 400, ())
    response = query.execute(database, "local", [row, invalid])
    assert len(response["results"]) == 2
    assert len(response["results"][0]["rows"][0]["large"]) == 440
    error = assert_error(response["results"][1])
    assert error["sqlite"]["code"] == sqlite3.SQLITE_ERROR
    assert response_bytes(response) <= budget
