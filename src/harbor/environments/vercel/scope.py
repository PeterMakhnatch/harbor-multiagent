"""Resolve the Vercel team and project required by Sandbox."""

from __future__ import annotations

import asyncio
import logging
import os
import re
from dataclasses import dataclass
from typing import Any

import httpx

# Project lookup and creation go through the SDK's ``vercel.projects`` helpers
# so the SDK owns endpoint versioning. Guarded like the imports in vercel.py:
# this module must stay importable when the extra is not installed.
_vercel_projects: Any = None
try:
    from vercel import projects as _vercel_projects_module

    _vercel_projects = _vercel_projects_module
except ImportError:
    pass

logger = logging.getLogger(__name__)

_API_BASE = "https://api.vercel.com"
DEFAULT_PROJECT_NAME = "harbor-sandbox"
_lock = asyncio.Lock()


@dataclass(frozen=True)
class _ResolvedScope:
    project_name: str
    team_id: str
    project_id: str


_harbor_resolved_scope: _ResolvedScope | None = None


class VercelScopeError(RuntimeError):
    """Raised when Harbor cannot determine an unambiguous Vercel scope."""


_NAME = re.compile(r"(?!\.{1,2}\Z)(?![a-z0-9._-]{0,97}---)[a-z0-9._-]{1,100}")
_ID = re.compile(r"[A-Za-z0-9_-]{1,128}")
_TOKEN = re.compile(r"[A-Za-z0-9._~+/-]{1,8192}={0,2}")


def _checked(value: Any, pattern: re.Pattern[str], field: str) -> str:
    if not isinstance(value, str) or not pattern.fullmatch(value):
        raise VercelScopeError(f"Invalid Vercel {field}.")
    return value


def _optional_env(key: str, pattern: re.Pattern[str]) -> str | None:
    value = os.environ.get(key)
    return _checked(value, pattern, key) if value else None


def _items(response: Any, key: str) -> tuple[list[dict[str, Any]], bool]:
    items = response[key]
    if not isinstance(items, list) or len(items) > 100:
        raise VercelScopeError(f"Invalid Vercel {key} response.")
    for item in items:
        _checked(item.get("id"), _ID, "API ID")
        if key == "projects":
            _checked(item.get("name"), _NAME, "project name")
    return items, response.get("pagination", {}).get("next") is not None


def _headers(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


async def _team(client: httpx.AsyncClient, token: str) -> str:
    # The SDK has no teams helper yet, so this one lookup stays on the REST API.
    response = await client.get(
        f"{_API_BASE}/v2/teams?limit=100", headers=_headers(token)
    )
    response.raise_for_status()
    teams, more = _items(response.json(), "teams")
    if len(teams) == 1 and not more:
        return str(teams[0]["id"])
    if not teams and not more:
        raise VercelScopeError(
            "Vercel Sandbox requires a team, and this token has access to none."
        )
    raise VercelScopeError(
        "VERCEL_TOKEN has access to multiple teams. Set VERCEL_TEAM_ID to choose one."
    )


async def _find_project(token: str, team_id: str, name: str) -> str | None:
    # The SDK exposes synchronous helpers; run them off the event loop.
    response = await asyncio.to_thread(
        _vercel_projects.get_projects,
        token=token,
        team_id=team_id,
        query={"search": name, "limit": 100},
    )
    projects, more = _items(response, "projects")
    matches = [project["id"] for project in projects if project.get("name") == name]
    if len(matches) > 1 or (more and not matches):
        raise VercelScopeError("Vercel project lookup is ambiguous.")
    return str(matches[0]) if matches else None


async def _project(token: str, team_id: str, name: str) -> str:
    if found := await _find_project(token, team_id, name):
        return found
    try:
        created = await asyncio.to_thread(
            _vercel_projects.create_project,
            body={"name": name},
            token=token,
            team_id=team_id,
        )
    except RuntimeError:
        # Creation can race a concurrent worker; whoever lost re-reads.
        if found := await _find_project(token, team_id, name):
            return found
        raise VercelScopeError("Failed to create Vercel project.") from None
    if not isinstance(created, dict) or created.get("name", name) != name:
        raise VercelScopeError("Invalid Vercel project creation response.")
    return _checked(created.get("id"), _ID, "project ID")


_warned_ignored_project_name = False


def _warn_ignored_project_name(project_name: str, *, source: str) -> None:
    """Ambient scope wins over a configured project name; say so, loudly.

    Sandboxes *and their cached snapshots* are project-scoped. Silently
    resolving to a different project than the one configured splits the
    snapshot cache invisibly (a permanent cache miss) and puts sandboxes
    somewhere the operator did not expect. Warn once per process.
    """
    global _warned_ignored_project_name
    if project_name == DEFAULT_PROJECT_NAME or _warned_ignored_project_name:
        return
    _warned_ignored_project_name = True
    logger.warning(
        "Configured Vercel project_name is IGNORED: scope is already "
        "pinned by %s. Sandboxes and cached snapshots are "
        "project-scoped, so they will live on the ambient project. Unset the "
        "ambient scope or drop project_name to make this deliberate.",
        source,
    )


async def ensure_scope(project_name: str = DEFAULT_PROJECT_NAME) -> None:
    """Populate missing Vercel scope variables from ``VERCEL_TOKEN``."""
    async with _lock:
        await _resolve_scope(project_name)


async def _resolve_scope(project_name: str) -> None:
    global _harbor_resolved_scope
    _checked(project_name, _NAME, "project name")
    token = _optional_env("VERCEL_TOKEN", _TOKEN)
    oidc = _optional_env("VERCEL_OIDC_TOKEN", _TOKEN)
    org_id = _optional_env("VERCEL_ORG_ID", _ID)
    team_id = _optional_env("VERCEL_TEAM_ID", _ID)
    project_id = _optional_env("VERCEL_PROJECT_ID", _ID)
    if org_id and team_id and org_id != team_id:
        raise VercelScopeError("VERCEL_ORG_ID and VERCEL_TEAM_ID disagree.")
    if resolved := _harbor_resolved_scope:
        if project_name != resolved.project_name:
            raise VercelScopeError(
                "This process already resolved a different Vercel project_name."
            )
        if org_id and org_id != resolved.team_id:
            raise VercelScopeError("VERCEL_ORG_ID disagrees with cached Vercel scope.")
        os.environ["VERCEL_TEAM_ID"] = resolved.team_id
        os.environ["VERCEL_PROJECT_ID"] = resolved.project_id
        return
    team_id = team_id or org_id
    if team_id and project_id:
        os.environ["VERCEL_TEAM_ID"] = team_id
        _warn_ignored_project_name(project_name, source="VERCEL_PROJECT_ID")
        return
    # OIDC credentials produced by `vercel env pull` carry their own linked
    # team/project scope. The SDK decodes that scope; the lookups below are
    # only needed for long-lived VERCEL_TOKEN authentication.
    if oidc:
        _warn_ignored_project_name(project_name, source="VERCEL_OIDC_TOKEN")
        return
    if not token:
        raise VercelScopeError(
            "Set VERCEL_TOKEN, or run `vercel link && vercel env pull`."
        )
    if _vercel_projects is None:
        raise VercelScopeError(
            "The Vercel SDK is not installed. Install it with "
            "`pip install 'harbor[vercel]'`."
        )
    try:
        if not team_id:
            async with httpx.AsyncClient(timeout=30) as client:
                team_id = await _team(client, token)
        project_id = project_id or await _project(token, team_id, project_name)
        os.environ["VERCEL_TEAM_ID"] = team_id
        os.environ["VERCEL_PROJECT_ID"] = project_id
        _harbor_resolved_scope = _ResolvedScope(
            project_name=project_name,
            team_id=team_id,
            project_id=project_id,
        )
    except VercelScopeError as error:
        raise error from None
    except Exception:
        raise VercelScopeError("Failed to resolve Vercel scope.") from None
