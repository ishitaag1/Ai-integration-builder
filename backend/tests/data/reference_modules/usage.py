"""Usage: scheduled events in the organization.

Endpoints (approved plan): users_get-current-user, then
scheduledEvents_list-scheduled-events for that organization.
Inferred: treating scheduled events as "usage" (assumption A1, accepted at review).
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
SCHEDULED_EVENTS = "scheduledEvents_list-scheduled-events"


def fetch_usage(client: ApiClient, settings: Settings) -> list[dict[str, Any]]:
    """Every scheduled event of the current user's organization."""
    me = client.call(CURRENT_USER)
    organization = require_path(me, "resource.current_organization", context="current user")
    records: list[dict[str, Any]] = []
    for event in paginate(client, SCHEDULED_EVENTS, params={"organization": organization}):
        records.append(
            {
                "event_uri": get_path(event, "uri"),
                "event_name": get_path(event, "name"),
                "status": get_path(event, "status"),
                "start_time": get_path(event, "start_time"),
                "end_time": get_path(event, "end_time"),
                "event_type": get_path(event, "event_type"),
            }
        )
    log.info("Fetched %d scheduled events", len(records))
    return records
