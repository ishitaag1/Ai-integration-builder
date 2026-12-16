"""Unit tests for the usage module, against the in-memory fake API."""

from __future__ import annotations

import pytest

from calendly_integration.errors import RateLimitError
from calendly_integration.usage import fetch_usage

ME = "users_get-current-user"
EVENTS = "scheduledEvents_list-scheduled-events"
ORG = "https://api.calendly.com/organizations/ORG1"


def _event(n: int, **overrides):
    event = {
        "uri": f"https://api.calendly.com/scheduled_events/E{n}",
        "name": f"Meeting {n}",
        "status": "active",
        "start_time": "2024-05-01T10:00:00Z",
        "end_time": "2024-05-01T10:30:00Z",
        "event_type": "https://api.calendly.com/event_types/T1",
    }
    event.update(overrides)
    return event


def _page(items, token=None):
    return {"collection": items, "pagination": {"next_page_token": token}}


def test_collects_events_across_pages(client, settings, fake_api):
    fake_api.add(ME, {"resource": {"current_organization": ORG}})
    fake_api.add(EVENTS, _page([_event(1)], token="next"), params={"organization": ORG})
    fake_api.add(EVENTS, _page([_event(2, status="canceled")]), params={"page_token": "next"})

    usage = fetch_usage(client, settings)

    assert [u["event_name"] for u in usage] == ["Meeting 1", "Meeting 2"]
    assert usage[1]["status"] == "canceled"
    assert set(usage[0]) == {
        "event_uri",
        "event_name",
        "status",
        "start_time",
        "end_time",
        "event_type",
    }
    assert fake_api.unmatched == []


def test_missing_optional_field_is_none(client, settings, fake_api):
    event = _event(1)
    del event["event_type"]
    fake_api.add(ME, {"resource": {"current_organization": ORG}})
    fake_api.add(EVENTS, _page([event]))
    assert fetch_usage(client, settings)[0]["event_type"] is None


def test_rate_limit_error_propagates_after_retries(client, settings, fake_api):
    fake_api.add(ME, {"resource": {"current_organization": ORG}})
    for _ in range(3):
        fake_api.add(EVENTS, {"message": "slow down"}, status=429, headers={"Retry-After": "1"})
    with pytest.raises(RateLimitError):
        fetch_usage(client, settings)
