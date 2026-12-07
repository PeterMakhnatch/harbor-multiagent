"""CLI organization selection policy over SDK membership responses."""

from harbor_client import AsyncHarborAPIClient
from harbor_client.types.my_organizations_item import MyOrganizationsItem

from harbor.constants import HARBOR_CLAIM_USERNAME_URL


class OrganizationSelectionError(RuntimeError):
    """The requested upload owner cannot be selected from caller memberships."""


async def resolve_owner_organization(
    client: AsyncHarborAPIClient, requested: str | None
) -> MyOrganizationsItem:
    wanted = requested.strip().casefold() if requested is not None else ""
    if requested is not None and not wanted:
        raise OrganizationSelectionError("Organization name cannot be empty.")
    organizations = [
        org async for org in client.account.list_organization_memberships()
    ]
    if requested is not None:
        for organization in organizations:
            if organization.name.casefold() == wanted:
                return organization
        display_matches = [
            organization
            for organization in organizations
            if (organization.display_name or "").casefold() == wanted
        ]
        if len(display_matches) == 1:
            return display_matches[0]
        if display_matches:
            slugs = ", ".join(sorted(org.name for org in display_matches))
            raise OrganizationSelectionError(
                f"Organization display name '{requested.strip()}' is ambiguous; "
                f"matching organizations: {slugs}."
            )
        available = ", ".join(sorted(org.name for org in organizations))
        raise OrganizationSelectionError(
            f"You are not a member of organization '{requested}'."
            + (f" Your organizations: {available}." if available else "")
        )
    for organization in organizations:
        if organization.kind == "personal":
            return organization
    raise OrganizationSelectionError(
        f"Claim your Harbor username first: {HARBOR_CLAIM_USERNAME_URL}"
    )
