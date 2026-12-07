"""CLI for managing hosted BYOK secrets (`harbor hub secrets ...`).

Includes the ``registry`` subgroup for private image registry secrets
(`harbor hub secrets registry add/list/delete`), mirroring the Secrets section
on the Hub profile page.
"""

import json
import os
import stat
import sys
from dataclasses import asdict
from pathlib import Path
from typing import Annotated, Any, cast
from uuid import UUID

from rich.console import Console
from rich.markup import escape
from rich.table import Table
from typer import Argument, Option, Typer, confirm

from harbor.auth.errors import AuthenticationError
from harbor.cli.utils import run_async

secrets_app = Typer(
    no_args_is_help=True, context_settings={"help_option_names": ["-h", "--help"]}
)
registry_app = Typer(
    no_args_is_help=True, context_settings={"help_option_names": ["-h", "--help"]}
)
secrets_app.add_typer(
    registry_app,
    name="registry",
    help="Manage private image registry secrets (Google Artifact Registry).",
)
console = Console()

_MAX_SERVICE_ACCOUNT_KEY_BYTES = 1024 * 1024


def _reject_nul(value: str | None, field: str) -> None:
    if value is not None and "\0" in value:
        console.print(f"[red]Error:[/red] {field} must not contain NUL bytes.")
        raise SystemExit(1)


def _print_exception(exc: Exception, sensitive_values: tuple[str, ...] = ()) -> None:
    message = str(exc)
    for sensitive in sensitive_values:
        if sensitive:
            message = message.replace(sensitive, "[redacted]")
    console.print(f"[red]{escape(message)}[/red]")


def _resolve_owner_org(org: str) -> dict[str, Any]:
    from harbor.api.client import create_client
    from harbor.auth.organization_selection import resolve_owner_organization

    async def resolve():
        async with create_client(require_auth=True) as api:
            return await resolve_owner_organization(api, org)

    try:
        owner_org = run_async(resolve()).model_dump(mode="json", by_alias=True)
    except (AuthenticationError, RuntimeError) as exc:
        _print_exception(exc)
        raise SystemExit(1) from None
    if owner_org is None or not owner_org.get("id"):
        console.print(
            "[red]Organization ownership is unavailable on this Harbor server.[/red]"
        )
        raise SystemExit(1)
    return owner_org


@secrets_app.command("add")
def add_secret(
    env_var: Annotated[
        str,
        Argument(
            help="Env var name the key is injected as (e.g. ANTHROPIC_API_KEY).",
            show_default=False,
        ),
    ],
    label: Annotated[
        str | None,
        Option(
            "--label",
            help="Optional free-form label shown when listing secrets (e.g. "
            "anthropic). Display only: it never decides which agent receives "
            "the secret, or which provider it authenticates.",
        ),
    ] = None,
    org: Annotated[
        str | None,
        Option(
            "--org",
            help="Store the secret on this organization (defaults to your personal org).",
        ),
    ] = None,
    job_id: Annotated[
        UUID | None,
        Option(
            "--job",
            help="Store the secret for one hosted job instead of account-wide.",
        ),
    ] = None,
    from_env: Annotated[
        bool,
        Option(
            "--from-env",
            help="Read the value from the local environment variable of the same "
            "name instead of prompting.",
        ),
    ] = False,
    yes: Annotated[
        bool,
        Option(
            "--yes",
            "-y",
            help="Confirm superseding an existing secret without prompting.",
        ),
    ] = False,
):
    """Store a hosted secret (replacement always requires confirmation)."""
    from harbor.hosted.api import ENV_VAR_RE
    from harbor.hosted.secrets import SecretReplacementRequired, set_hosted_secret

    if not ENV_VAR_RE.fullmatch(env_var) or "\n" in env_var or "\r" in env_var:
        console.print(
            "[red]Error:[/red] env var names look like ANTHROPIC_API_KEY "
            "(uppercase letters, digits, underscores)."
        )
        raise SystemExit(1)

    _reject_nul(label, "--label")
    if org is not None and job_id is not None:
        console.print("[red]Error:[/red] --org cannot be combined with --job.")
        raise SystemExit(1)

    if from_env:
        value = os.environ.get(env_var)
        if not value:
            console.print(
                f"[red]Error:[/red] {escape(env_var)} is not set in your environment."
            )
            raise SystemExit(1)
    else:
        import getpass

        value = getpass.getpass(f"Value for {env_var} (hidden): ")
        if not value:
            console.print("[red]Error:[/red] no value entered.")
            raise SystemExit(1)

    if "\0" in value:
        console.print("[red]Error:[/red] secret values must not contain NUL bytes.")
        raise SystemExit(1)

    owner_org = _resolve_owner_org(org) if org is not None else None
    owner_org_id = str(owner_org["id"]) if owner_org is not None else None

    try:
        try:
            secret = run_async(
                set_hosted_secret(
                    env_var,
                    value,
                    provider=label,
                    org_id=owner_org_id,
                    job_id=job_id,
                )
            )
        except SecretReplacementRequired as replacement:
            suffix = (
                f" ending in ****{escape(replacement.last4)}"
                if replacement.last4
                else ""
            )
            console.print(
                f"An active [bold]{escape(env_var)}[/bold]{suffix} already exists."
            )
            if not yes and not confirm(
                "Supersede it? The existing value will be revoked immediately"
            ):
                console.print("Cancelled; the existing secret was not changed.")
                return
            secret = run_async(
                set_hosted_secret(
                    env_var,
                    value,
                    provider=label,
                    org_id=owner_org_id,
                    job_id=job_id,
                    supersede_secret_id=replacement.secret_id,
                )
            )
    except (AuthenticationError, RuntimeError) as exc:
        _print_exception(exc, (value,))
        raise SystemExit(1) from None

    scope_label = (
        f"job {escape(str(secret.job_id))}"
        if secret.scope == "job"
        else f"organization {escape(str(owner_org.get('name') or org))}"
        if owner_org is not None
        else "your personal organization"
    )
    console.print(
        f"[green]Stored[/green] [bold]{escape(secret.env_var)}[/bold] "
        f"(****{escape(secret.value_last4 or '')}) for {scope_label}."
    )


@secrets_app.command("list")
def list_secrets(
    org: Annotated[
        str | None,
        Option("--org", help="Only show secrets stored on this organization."),
    ] = None,
    job_id: Annotated[
        UUID | None,
        Option("--job", help="Only show secrets for this hosted job."),
    ] = None,
    show_all: Annotated[
        bool,
        Option("--include-revoked", help="Also list revoked secrets."),
    ] = False,
):
    """List hosted secrets (metadata only; values are never shown)."""
    from harbor.hosted.secrets import list_hosted_secrets

    if org is not None and job_id is not None:
        console.print("[red]Error:[/red] --org cannot be combined with --job.")
        raise SystemExit(1)

    owner_org = _resolve_owner_org(org) if org is not None else None
    owner_org_id = str(owner_org["id"]) if owner_org is not None else None

    try:
        secrets = run_async(
            list_hosted_secrets(
                org_id=owner_org_id,
                job_id=job_id,
                status="all" if show_all else "active",
            )
        )
    except (AuthenticationError, RuntimeError) as exc:
        _print_exception(exc)
        raise SystemExit(1) from None

    if not secrets:
        console.print("No hosted secrets configured.")
        return

    table = Table(show_header=True, header_style="bold", padding=(0, 2))
    table.add_column("Env var", style="cyan")
    table.add_column("Scope")
    table.add_column("Label", style="dim")
    table.add_column("Value")
    table.add_column("Status")
    table.add_column("Created", style="dim")

    for secret in secrets:
        scope = f"job {escape(str(secret.job_id))}" if secret.scope == "job" else "user"
        status_style = "green" if secret.status == "active" else "dim"
        table.add_row(
            escape(secret.env_var),
            scope,
            escape(secret.provider or ""),
            f"****{escape(secret.value_last4 or '')}",
            f"[{status_style}]{escape(secret.status)}[/{status_style}]",
            escape((secret.created_at or "")[:19].replace("T", " ")),
        )

    console.print(table)


@secrets_app.command("delete")
def delete_secret(
    env_var: Annotated[
        str,
        Argument(help="Env var name of the secret to delete.", show_default=False),
    ],
    org: Annotated[
        str | None,
        Option("--org", help="Delete the secret stored on this organization."),
    ] = None,
    job_id: Annotated[
        UUID | None,
        Option("--job", help="Delete the job-scoped secret instead of account-wide."),
    ] = None,
    purge: Annotated[
        bool,
        Option(
            "--purge",
            help="Hard-delete all rows for this env var instead of revoking.",
        ),
    ] = False,
):
    """Revoke a hosted secret so it is no longer injected into trials."""
    from harbor.hosted.secrets import delete_hosted_secret

    if org is not None and job_id is not None:
        console.print("[red]Error:[/red] --org cannot be combined with --job.")
        raise SystemExit(1)

    owner_org = _resolve_owner_org(org) if org is not None else None
    owner_org_id = str(owner_org["id"]) if owner_org is not None else None

    try:
        affected = run_async(
            delete_hosted_secret(
                env_var,
                org_id=owner_org_id,
                job_id=job_id,
                purge=purge,
            )
        )
    except (AuthenticationError, RuntimeError) as exc:
        _print_exception(exc)
        raise SystemExit(1) from None

    if affected == 0:
        console.print(
            f"No active secret named [bold]{escape(env_var)}[/bold] was found."
        )
        return
    action = "Purged" if purge else "Revoked"
    console.print(f"[green]{action}[/green] [bold]{escape(env_var)}[/bold].")


def _read_service_account_file(path: Path) -> bytearray:
    descriptor = os.open(path, os.O_RDONLY | os.O_NONBLOCK)
    try:
        file_info = os.fstat(descriptor)
        if not stat.S_ISREG(file_info.st_mode):
            raise ValueError("key file must be a regular file")
        if file_info.st_size > _MAX_SERVICE_ACCOUNT_KEY_BYTES:
            raise ValueError("key file exceeds the 1 MiB size limit")
        data = bytearray()
        while len(data) <= _MAX_SERVICE_ACCOUNT_KEY_BYTES:
            chunk = os.read(
                descriptor,
                min(64 * 1024, _MAX_SERVICE_ACCOUNT_KEY_BYTES + 1 - len(data)),
            )
            if not chunk:
                break
            data.extend(chunk)
        if len(data) > _MAX_SERVICE_ACCOUNT_KEY_BYTES:
            raise ValueError("key file exceeds the 1 MiB size limit")
        return data
    finally:
        os.close(descriptor)


def _read_service_account_key(from_file: Path | None) -> str:
    """Read the SA key from --from-file or piped stdin, never an interactive TTY.

    A multi-line JSON paste doesn't survive hidden prompts, so interactive
    callers are pointed at the two supported channels instead of a prompt.
    """
    if from_file is not None:
        try:
            return _read_service_account_file(from_file).decode("utf-8")
        except FileNotFoundError:
            console.print(
                f"[red]Error:[/red] key file not found: {escape(str(from_file))}"
            )
            raise SystemExit(1) from None
        except UnicodeDecodeError:
            console.print(
                f"[red]Error:[/red] key file must be valid UTF-8: "
                f"{escape(str(from_file))}"
            )
            raise SystemExit(1) from None
        except ValueError as exc:
            console.print(
                f"[red]Error:[/red] {escape(str(exc))}: {escape(str(from_file))}"
            )
            raise SystemExit(1) from None
        except OSError as exc:
            console.print(
                f"[red]Error:[/red] could not read key file {escape(str(from_file))}: "
                f"{escape(exc.strerror or str(exc))}"
            )
            raise SystemExit(1) from None
    if sys.stdin.isatty():
        console.print(
            "[red]Error:[/red] pass the service-account key with "
            "--from-file key.json (or pipe it on stdin)."
        )
        raise SystemExit(1)
    return cast(str, sys.stdin.read())


@registry_app.command("add")
def add_registry_credential_cmd(
    registry_host: Annotated[
        str,
        Argument(
            help="Registry docker host, e.g. us-east1-docker.pkg.dev.",
            show_default=False,
        ),
    ],
    name: Annotated[
        str | None,
        Option(
            "--name",
            help="Display name for the credential (used to select it at launch). "
            "Defaults to the service account email. Re-using a name rotates "
            "that credential.",
        ),
    ] = None,
    from_file: Annotated[
        Path | None,
        Option(
            "--from-file",
            help="Path to the service-account JSON key file. Omit to pipe the "
            "key on stdin.",
        ),
    ] = None,
    yes: Annotated[
        bool,
        Option(
            "--yes",
            "-y",
            help="Confirm superseding an existing credential without prompting.",
        ),
    ] = False,
):
    """Store a registry pull secret (encrypted server-side, never shown).

    Hosted jobs whose tasks use a private image on this host authenticate the
    pull with it. Scope the service account to artifactregistry.reader on the
    specific repositories — Harbor treats the key as an opaque pull secret and
    cannot narrow it for you.
    """
    from harbor.hosted.registry_credentials import (
        GAR_HOST_RE,
        MAX_DISPLAY_NAME_LENGTH,
        RegistryCredentialReplacementRequired,
        add_registry_credential,
        parse_service_account_json,
    )

    _reject_nul(registry_host, "registry host")
    if not GAR_HOST_RE.match(registry_host):
        console.print(
            "[red]Error:[/red] registry host must be a Google Artifact Registry "
            "docker host like us-east1-docker.pkg.dev."
        )
        raise SystemExit(1)

    _reject_nul(name, "--name")
    raw_key = _read_service_account_key(from_file)
    _reject_nul(raw_key, "service-account JSON")
    try:
        normalized, fingerprint = parse_service_account_json(raw_key)
    except ValueError as exc:
        console.print(f"[red]Error:[/red] {escape(str(exc))}")
        raise SystemExit(1) from None

    display_name = name or fingerprint
    _reject_nul(display_name, "display name")
    if not display_name or len(display_name) > MAX_DISPLAY_NAME_LENGTH:
        console.print(
            f"[red]Error:[/red] --name must be 1-{MAX_DISPLAY_NAME_LENGTH} characters."
        )
        raise SystemExit(1)

    try:
        try:
            credential = run_async(
                add_registry_credential(registry_host, display_name, normalized)
            )
        except RegistryCredentialReplacementRequired as replacement:
            identity = (
                f" (existing identity {escape(replacement.fingerprint)})"
                if replacement.fingerprint
                else ""
            )
            console.print(
                f"A registry secret named [bold]{escape(display_name)}[/bold]"
                f" already exists{identity}."
            )
            if not yes and not confirm(
                "Supersede it? Existing shares will end immediately"
            ):
                console.print("Cancelled; the existing credential was not changed.")
                return
            credential = run_async(
                add_registry_credential(
                    registry_host,
                    display_name,
                    normalized,
                    supersede_credential_id=replacement.credential_id,
                )
            )
    except (AuthenticationError, RuntimeError) as exc:
        _print_exception(exc, (raw_key, normalized))
        raise SystemExit(1) from None

    console.print(
        f"[green]Stored[/green] registry secret "
        f"[bold]{escape(credential.display_name)}[/bold] for "
        f"[cyan]{escape(credential.registry_host)}[/cyan] "
        f"(service account {escape(str(credential.fingerprint))})."
    )
    console.print(
        "Select it at launch with --registry-secret "
        f"'{escape(credential.registry_host)}={escape(credential.display_name)}' if you add "
        "more credentials for this host."
    )


@registry_app.command("list")
def list_registry_credentials_cmd(
    show_all: Annotated[
        bool,
        Option("--include-revoked", help="Also list revoked registry secrets."),
    ] = False,
    as_json: Annotated[
        bool,
        Option("--json", help="Print registry secrets as JSON."),
    ] = False,
):
    """List registry secrets (metadata only; keys are never shown)."""
    from harbor.hosted.registry_credentials import list_registry_credentials

    try:
        credentials = run_async(
            list_registry_credentials(status="all" if show_all else "active")
        )
    except (AuthenticationError, RuntimeError) as exc:
        _print_exception(exc)
        raise SystemExit(1) from None

    if as_json:
        print(
            json.dumps(
                [asdict(credential) for credential in credentials],
                indent=2,
                ensure_ascii=False,
            )
        )
        return

    if not credentials:
        console.print("No registry secrets configured.")
        return

    table = Table(show_header=True, header_style="bold", padding=(0, 2))
    table.add_column("Host", style="cyan")
    table.add_column("Name")
    table.add_column("Service account", style="dim")
    table.add_column("Status")
    table.add_column("Created", style="dim")
    table.add_column("ID", style="dim")

    for credential in credentials:
        status_style = "green" if credential.status == "active" else "dim"
        table.add_row(
            escape(credential.registry_host),
            escape(credential.display_name),
            escape(credential.fingerprint or ""),
            f"[{status_style}]{escape(credential.status)}[/{status_style}]",
            escape((credential.created_at or "")[:19].replace("T", " ")),
            escape(credential.id),
        )

    console.print(table)


@registry_app.command("delete")
def delete_registry_credential_cmd(
    credential: Annotated[
        str,
        Argument(
            help="Credential ID (UUID) or display name.",
            show_default=False,
        ),
    ],
    purge: Annotated[
        bool,
        Option(
            "--purge",
            help="Hard-delete the credential instead of revoking it.",
        ),
    ] = False,
):
    """Revoke a registry secret so future jobs can no longer use it.

    Running jobs that already claimed it keep working; a revoked credential
    fails the worker's re-check on retries. Accepts the credential ID from
    `harbor hub secrets registry list`, or its display name when unambiguous.
    """
    from harbor.hosted.registry_credentials import (
        delete_registry_credential,
        list_registry_credentials,
    )

    _reject_nul(credential, "credential ID or display name")
    try:
        credential_id = str(UUID(credential))
    except ValueError:
        # Resolve a display name to an id. Revoke targets active rows only;
        # purge may target a revoked row, so it searches everything.
        try:
            candidates = run_async(
                list_registry_credentials(status="all" if purge else "active")
            )
        except (AuthenticationError, RuntimeError) as exc:
            _print_exception(exc)
            raise SystemExit(1) from None
        matches = [c for c in candidates if c.display_name == credential]
        if not matches:
            console.print(
                f"[red]Error:[/red] no registry secret named "
                f"[bold]{escape(credential)}[/bold] was found."
            )
            raise SystemExit(1)
        if len(matches) > 1:
            console.print(
                f"[red]Error:[/red] several credentials are named "
                f"[bold]{escape(credential)}[/bold]; pass an ID instead:"
            )
            for match in matches:
                console.print(
                    escape(f"  {match.id}  {match.registry_host}  [{match.status}]")
                )
            raise SystemExit(1)
        credential_id = matches[0].id

    try:
        affected = run_async(delete_registry_credential(credential_id, purge=purge))
    except (AuthenticationError, RuntimeError) as exc:
        _print_exception(exc)
        raise SystemExit(1) from None

    if affected == 0:
        console.print("No matching credential was deleted (it may already be revoked).")
        return
    action = "Purged" if purge else "Revoked"
    console.print(f"[green]{action}[/green] registry secret {escape(credential_id)}.")
