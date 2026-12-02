"""Translate SDK problem bodies into the hosted CLI's existing errors."""

import re
from typing import Any
from uuid import UUID

import httpx
from pydantic import BaseModel

from harbor.api.client import BaseError, HarborAPIError

_CONTROL_CHARACTERS = re.compile(r"[\x00-\x1f\x7f-\x9f]")


def problem_details(error: HarborAPIError) -> dict[str, Any]:
    """Read a typed problem without including bearer headers or secret inputs."""
    body = error.body
    if isinstance(body, BaseError):
        body = body.model_dump_original()
    elif isinstance(body, BaseModel):
        body = body.model_dump(by_alias=True)
    if not isinstance(body, dict):
        return {}
    problem = body.get("error", body)
    return problem if isinstance(problem, dict) else {}


def has_control_characters(value: str) -> bool:
    return _CONTROL_CHARACTERS.search(value) is not None


def is_service_account_email(value: str) -> bool:
    return (
        value.count("@") == 1
        and not value.startswith("@")
        and not value.endswith("@")
        and not has_control_characters(value)
        and not any(character.isspace() for character in value)
    )


def replacement_details(
    error: HarborAPIError, *, problem_type: str
) -> dict[str, Any] | None:
    """Only the reviewed replacement-required problem permits confirmation."""
    if error.status_code != 409:
        return None
    problem = problem_details(error)
    if (
        problem.get("_tag") != problem_type
        and problem.get("code") != "replacement_required"
    ):
        return None
    existing = problem.get("existing")
    if not isinstance(existing, dict):
        return None
    existing_id = existing.get("id")
    if not (
        isinstance(existing_id, UUID)
        or (isinstance(existing_id, str) and existing_id.strip())
    ):
        return None

    details: dict[str, Any] = {"id": existing_id}
    last4 = existing.get("value_last4")
    if isinstance(last4, str) and len(last4) == 4 and not has_control_characters(last4):
        details["value_last4"] = last4
    fingerprint = existing.get("fingerprint")
    if isinstance(fingerprint, str) and is_service_account_email(fingerprint):
        details["fingerprint"] = fingerprint
    return details


def hosted_api_failure(
    action: str, error: HarborAPIError | httpx.RequestError
) -> RuntimeError:
    if isinstance(error, HarborAPIError) and error.status_code is not None:
        return RuntimeError(f"{action} failed (HTTP {error.status_code})")
    return RuntimeError(f"{action} failed")
