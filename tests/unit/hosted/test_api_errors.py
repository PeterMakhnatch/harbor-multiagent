from typing import Any
from uuid import UUID

import httpx
import pytest
from pydantic import BaseModel, Field

from harbor.api.client import HarborAPIError
from harbor.hosted.api_errors import (
    hosted_api_failure,
    problem_details,
    replacement_details,
)

SECRET = "secret-input-that-must-not-leak"
PRIVATE_KEY = """-----BEGIN PRIVATE KEY-----\n{SECRET}\n-----END PRIVATE KEY-----"""
PROBLEM_TYPE = "SecretReplacementRequired"


def _error(body: Any, *, status_code: int | None = 409) -> HarborAPIError:
    return HarborAPIError(status_code=status_code, body=body)


def _replacement(existing: Any, *, status_code: int = 409) -> HarborAPIError:
    return _error(
        {
            "_tag": PROBLEM_TYPE,
            "code": "replacement_required",
            "existing": existing,
        },
        status_code=status_code,
    )


def test_problem_details_reads_dicts_and_real_pydantic_aliases() -> None:
    class Body(BaseModel):
        problem: dict[str, Any] = Field(alias="error")

    problem = {"code": "quota_exceeded"}
    assert problem_details(_error({"error": problem})) == problem
    assert problem_details(_error(problem)) == problem
    assert problem_details(_error(Body(error=problem))) == problem


@pytest.mark.parametrize("body", [None, SECRET, {"error": [SECRET]}])
def test_problem_details_rejects_non_dict_bodies_and_problems(body: Any) -> None:
    assert problem_details(_error(body)) == {}


@pytest.mark.parametrize("existing_id", [None, True, {}, [], " "])
def test_replacement_details_rejects_invalid_ids(existing_id: Any) -> None:
    error = _replacement({"id": existing_id, "value_last4": "wxyz"})
    assert replacement_details(error, problem_type=PROBLEM_TYPE) is None
    assert replacement_details(_replacement(SECRET), problem_type=PROBLEM_TYPE) is None


def test_replacement_details_retains_uuid_and_projects_safe_metadata() -> None:
    existing_id = UUID("12345678-1234-5678-1234-567812345678")
    error = _replacement(
        {
            "id": existing_id,
            "value_last4": "wxyz",
            "fingerprint": "owner@example.com",
            "value": SECRET,
            "service_account_json": PRIVATE_KEY,
        }
    )
    assert replacement_details(error, problem_type=PROBLEM_TYPE) == {
        "id": existing_id,
        "value_last4": "wxyz",
        "fingerprint": "owner@example.com",
    }


@pytest.mark.parametrize("last4", [1234, "abc", "wx\nz", "wx\x7fz"])
def test_replacement_details_omits_malformed_or_unsafe_last4(last4: Any) -> None:
    details = replacement_details(
        _replacement({"id": "old", "value_last4": last4}),
        problem_type=PROBLEM_TYPE,
    )
    assert details == {"id": "old"}


@pytest.mark.parametrize(
    "fingerprint",
    [None, "not-an-email", "owner @example.com", f"owner@example.com\n{PRIVATE_KEY}"],
)
def test_replacement_details_omits_unsafe_fingerprints(fingerprint: Any) -> None:
    details = replacement_details(
        _replacement({"id": "old", "fingerprint": fingerprint}),
        problem_type=PROBLEM_TYPE,
    )
    assert details == {"id": "old"}
    assert PRIVATE_KEY not in str(details)


def test_replacement_details_requires_reviewed_conflict() -> None:
    existing = {"id": "old"}
    conflict = _replacement(existing, status_code=400)
    assert replacement_details(conflict, problem_type=PROBLEM_TYPE) is None
    other = _error({"_tag": "Other", "code": "other", "existing": existing})
    assert replacement_details(other, problem_type=PROBLEM_TYPE) is None


@pytest.mark.parametrize(
    "body", [SECRET, {"message": SECRET}, {"error": {"message": SECRET}}]
)
def test_hosted_api_failure_preserves_status_without_sdk_body_echo(body: Any) -> None:
    failure = hosted_api_failure("Setting hosted secret", _error(body, status_code=400))
    message = str(failure)
    assert "Setting hosted secret" in message and "400" in message
    assert SECRET not in message


def test_hosted_api_failure_omits_none_status_and_sdk_body() -> None:
    failure = hosted_api_failure(
        "Setting hosted secret", _error(SECRET, status_code=None)
    )
    message = str(failure)
    assert "Setting hosted secret" in message and "HTTP" not in message
    assert SECRET not in message


def test_hosted_api_failure_does_not_echo_transport_message_or_request() -> None:
    request = httpx.Request(
        "POST", f"https://example.invalid/secrets?value={SECRET}", content=SECRET
    )
    error = httpx.RequestError(f"connection failed: {SECRET}", request=request)
    message = str(hosted_api_failure("Setting hosted secret", error))
    assert "Setting hosted secret" in message
    assert SECRET not in message
