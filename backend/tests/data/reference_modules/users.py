"""Users: members of the organization the access token belongs to.

Endpoints (approved plan): users_get-current-user, then
organizations_list-organization-memberships for that organization. No inferred items.
"""

from __future__ import annotations

from typing import Any

from .client import ApiClient
from .config import Settings
from .fields import get_path, require_path
from .logging_setup import get_logger
from .pagination import paginate

log = get_logger(__name__)

CURRENT_USER = "users_get-current-user"
MEMBERSHIPS = "organizations_list-organization-memberships"


def fetch_users(client: ApiClient, settings: Settings) -> list[dict[str, Any]]:
    """Every member of the current user's organization, one record per membership."""
    me = client.call(CURRENT_USER)
    organization = require_path(me, "resource.current_organization", context="current user")
    records: list[dict[str, Any]] = []
    for membership in paginate(client, MEMBERSHIPS, params={"organization": organization}):
        records.append(
            {
                "user_uri": get_path(membership, "user.uri"),
                "name": get_path(membership, "user.name"),
                "email": get_path(membership, "user.email"),
                "role": get_path(membership, "role"),
                "timezone": get_path(membership, "user.timezone"),
                "created_at": get_path(membership, "created_at"),
            }
        )
    log.info("Fetched %d users", len(records))
    return records
