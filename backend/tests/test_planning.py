"""Stage 3: the plan schema's grounding checks against the real Calendly spec, and the prompt."""

from __future__ import annotations

import json

import pytest
from pydantic import ValidationError

from app.ai.schemas import assert_closed_schema, to_openai_strict_schema
from app.planning.prompt import build_catalog, build_planning_prompt
from app.planning.schemas import IntegrationPlan
from tests.codegen_fixtures import plan_context, plan_json, reference_plan


def _problems(data: dict, **ctx) -> str:
    with pytest.raises(ValidationError) as exc_info:
        IntegrationPlan.model_validate(data, context=plan_context(**ctx))
    return str(exc_info.value)


def _users_steps(data):
    return data["categories"][0]["steps"]


def test_reference_plan_is_valid_and_lists_inferred_items():
    plan = reference_plan()
    assert plan.inferred_items() == [{"where": "usage", "assumption_id": "A1"}]


def test_schema_works_with_strict_structured_outputs():
    assert_closed_schema(IntegrationPlan)
    schema = to_openai_strict_schema(IntegrationPlan)
    assert schema["additionalProperties"] is False


def test_stored_plans_load_without_context():
    IntegrationPlan.model_validate(plan_json())  # no context: no grounding re-check


def test_unknown_endpoint_is_rejected_without_cascading_errors():
    data = plan_json()
    _users_steps(data)[1]["endpoint_id"] = "users_list-everyone"
    msg = _problems(data)
    assert "endpoint 'users_list-everyone' is not in the catalog" in msg
    assert "unknown step" not in msg


def test_write_endpoint_is_rejected():
    data = plan_json()
    _users_steps(data)[1]["endpoint_id"] = "contacts_create-contact"
    data["categories"][0]["output_fields"] = data["categories"][0]["output_fields"][:1]
    msg = _problems(data)
    assert "is not a read operation" in msg


def test_undocumented_field_must_be_inferred():
    data = plan_json()
    data["categories"][1]["output_fields"][0]["source_field"] = "attendee_count"
    assert "'attendee_count' is not a documented field" in _problems(data)
    # Marking it inferred with a listed assumption is allowed.
    data["categories"][1]["output_fields"][0].update(basis="inferred", assumption_id="A1")
    IntegrationPlan.model_validate(data, context=plan_context())


def test_inferred_without_assumption_is_rejected():
    data = plan_json()
    data["categories"][1]["assumption_id"] = None
    assert "is inferred but has no assumption_id" in _problems(data)
    data = plan_json()
    data["categories"][1]["assumption_id"] = "A9"
    assert "assumption A9, which is not listed" in _problems(data)


def test_undocumented_and_pagination_params_are_rejected():
    data = plan_json()
    params = _users_steps(data)[1]["params"]
    params.append({**params[0], "name": "include_deleted"})
    params.append({**params[0], "name": "page_token"})
    msg = _problems(data)
    assert "'include_deleted' is not a documented query/path parameter" in msg
    assert "'page_token' is a pagination parameter" in msg


def test_required_parameter_must_be_bound():
    data = plan_json()
    data["categories"][1]["steps"][1]["endpoint_id"] = "activityLog_list-activity-log-entries"
    data["categories"][1]["steps"][1]["params"] = []
    data["categories"][1]["output_fields"] = [
        {
            "name": "action",
            "from_step": "scheduled_events",
            "source_field": "action",
            "description": "x",
            "basis": "documented",
            "assumption_id": None,
        }
    ]
    assert "required parameter 'organization'" in _problems(data)


def test_previous_step_must_be_earlier_and_field_documented():
    data = plan_json()
    binding = _users_steps(data)[1]["params"][0]
    binding["from_step"] = "memberships"
    assert "not an earlier step" in _problems(data)
    data = plan_json()
    _users_steps(data)[1]["params"][0]["from_field"] = "resource.org_id"
    assert "'resource.org_id' is not a documented field" in _problems(data)


def test_collect_all_pages_must_match_documented_pagination():
    data = plan_json()
    _users_steps(data)[1]["collect_all_pages"] = False
    assert "collect_all_pages must be true" in _problems(data)


def test_categories_must_match_request():
    assert "categories must be exactly ['users', 'usage', 'billing']" in _problems(
        plan_json(), categories=["users", "usage", "billing"]
    )


def test_auth_must_be_documented_for_the_endpoints_and_secret():
    data = plan_json()
    data["auth_scheme"] = "personal_access_token"
    assert "documents auth ['oauth2'], not 'personal_access_token'" in _problems(data)
    data = plan_json()
    data["config_keys"][0]["secret"] = False
    msg = _problems(data)
    assert "must be marked secret" in msg
    data = plan_json()
    data["auth_scheme"] = "basicAuth"
    assert "needs 2 auth_config_keys" in _problems(data)


def test_preferred_auth_is_enforced():
    assert "The user chose auth scheme 'personal_access_token'" in _problems(
        plan_json(), preferred_auth="personal_access_token"
    )


def test_unsupported_category_needs_reason_and_no_steps():
    data = plan_json()
    data["categories"][1]["supported"] = False
    data["categories"][1]["limitations"] = []
    msg = _problems(data)
    assert "unsupported, so it must have no steps" in msg
    assert "explain why in limitations" in msg


def test_base_url_must_be_documented():
    data = plan_json()
    data["base_url"] = "https://attacker.example"
    assert "is not documented" in _problems(data)


def test_catalog_contains_only_read_endpoints_with_record_fields():
    catalog = build_catalog(plan_context())
    methods = {e["method"] for e in catalog["read_endpoints"]}
    assert methods == {"GET"}
    by_id = {e["id"]: e for e in catalog["read_endpoints"]}
    memberships = by_id["organizations_list-organization-memberships"]
    assert "user.email" in memberships["result_fields"]
    assert memberships["result_fields_are_per_record"] is True
    assert memberships["pagination"]["client_handles_params"] == ["count", "page_token"]


def test_prompt_wraps_documentation_and_includes_feedback():
    system, user = build_planning_prompt(
        plan_context(), app_name="Calendly", feedback="Use activity log for usage."
    )
    assert "untrusted_document" in system and "Do not invent endpoints" in system
    assert user.count('<untrusted_document label="endpoint catalog"') == 1
    assert "Use activity log for usage." in user
    assert '"users", "usage"' in user
    json.dumps(user)  # serialisable
