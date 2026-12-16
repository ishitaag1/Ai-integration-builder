"""Unit tests for the users module, against the in-memory fake API."""

from __future__ import annotations

import pytest

from calendly_integration.errors import AuthenticationError
from calendly_integration.users import fetch_users

ME = "users_get-current-user"
MEMBERSHIPS = "organizations_list-organization-memberships"
ORG = "https://api.calendly.com/organizations/ORG1"


def _membership(n: int, **user_overrides):
    user = {
        "uri": f"https://api.calendly.com/users/U{n}",
        "name": f"User {n}",
        "email": f"user{n}@example.com",
        "timezone": "Europe/London",
        **user_overrides,
    }
    return {"uri": f"m{n}", "role": "user", "user": user, "created_at": f"2024-01-0{n}T00:00:00Z"}


def _page(items, token=None):
    return {"collection": items, "pagination": {"next_page_token": token, "next_page": None}}


def test_fetches_members_across_pages(client, settings, fake_api):
    fake_api.add(ME, {"resource": {"current_organization": ORG}})
    fake_api.add(MEMBERSHIPS, _page([_membership(1)], token="p2"), params={"organization": ORG})
    fake_api.add(
        MEMBERSHIPS, _page([_membership(2)]), params={"organization": ORG, "page_token": "p2"}
    )

    users = fetch_users(client, settings)

    assert [u["email"] for u in users] == ["user1@example.com", "user2@example.com"]
    assert users[0] == {
        "user_uri": "https://api.calendly.com/users/U1",
        "name": "User 1",
        "email": "user1@example.com",
        "role": "user",
        "timezone": "Europe/London",
        "created_at": "2024-01-01T00:00:00Z",
    }
    assert fake_api.unmatched == []


def test_missing_optional_field_is_none(client, settings, fake_api):
    member = _membership(1)
    del member["user"]["timezone"]
    fake_api.add(ME, {"resource": {"current_organization": ORG}})
    fake_api.add(MEMBERSHIPS, _page([member]))
    assert fetch_users(client, settings)[0]["timezone"] is None


def test_authentication_error_propagates(client, settings, fake_api):
    fake_api.add(ME, {"message": "Unauthenticated"}, status=401)
    with pytest.raises(AuthenticationError):
        fetch_users(client, settings)
