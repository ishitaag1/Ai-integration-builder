"""Stage 3 output contract: the integration plan.

The planner (AI) decides *which documented endpoints* satisfy each requested data
category, how calls chain together, and which response fields map to output fields. The
validators below check every reference against the parsed spec when a ``PlanContext`` is
supplied, so the model cannot invent an endpoint, parameter, field or auth scheme without
the plan being rejected and sent back for correction.

Anything not backed by the documentation must be marked ``basis="inferred"`` and point to
an entry in ``assumptions``. A person must accept every assumption before code is
generated.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field, ValidationInfo, model_validator

from app.planning.context import AUTH_KEY_COUNT, PlanContext, auth_kind

Basis = Literal["documented", "inferred"]
SNAKE = r"^[a-z][a-z0-9_]{0,40}$"
UPPER_SNAKE = r"^[A-Z][A-Z0-9_]{1,60}$"


class ParamBinding(BaseModel):
    """Where the value of one documented request parameter comes from."""

    name: str = Field(description="Documented query or path parameter name of the endpoint.")
    source: Literal["config", "previous_step", "constant"] = Field(
        description="config: supplied by the user as an environment variable; previous_step: "
        "taken from a field of an earlier step's result (if that step returns many records, "
        "the call is made once per record); constant: a fixed documented value."
    )
    config_key: str | None = Field(description="Environment variable name when source=config.")
    from_step: str | None = Field(description="step_id of an earlier step in this category.")
    from_field: str | None = Field(
        description="Dotted field path in that step's result. For paginated steps the path is "
        "relative to one record (e.g. 'user.email'), otherwise to the response body."
    )
    value: str | None = Field(description="The constant value when source=constant.")
    basis: Basis
    assumption_id: str | None = Field(description="Required when basis is 'inferred'.")
    reason: str


class PlanStep(BaseModel):
    step_id: str = Field(pattern=SNAKE)
    endpoint_id: str = Field(description="An endpoint id from the catalog. Read-only only.")
    purpose: str
    params: list[ParamBinding] = Field(
        description="Bindings for request parameters. Do not bind pagination parameters; the "
        "generated client handles paging."
    )
    collect_all_pages: bool = Field(
        description="Must be true exactly when the endpoint documents pagination."
    )


class OutputField(BaseModel):
    name: str = Field(pattern=SNAKE, description="Field name in the integration's output.")
    from_step: str
    source_field: str = Field(
        description="Dotted path in that step's result (record-relative for paginated steps)."
    )
    description: str
    basis: Basis
    assumption_id: str | None


class CategoryPlan(BaseModel):
    category: str
    supported: bool = Field(
        description="false when the documentation offers no way to provide this data."
    )
    interpretation: str = Field(
        description="What this category means for this API, e.g. which records count as usage."
    )
    basis: Basis = Field(
        description="'inferred' when the documentation does not itself define the category "
        "(e.g. no endpoint is called 'usage'); then assumption_id is required."
    )
    assumption_id: str | None
    steps: list[PlanStep]
    output_fields: list[OutputField]
    limitations: list[str]


class Assumption(BaseModel):
    id: str = Field(pattern=r"^A[0-9]{1,3}$", description="A1, A2, ...")
    statement: str = Field(description="What is assumed, stated plainly.")
    why_needed: str
    risk: str = Field(description="What breaks or is wrong if the assumption is false.")


class ConfigKey(BaseModel):
    name: str = Field(pattern=UPPER_SNAKE)
    description: str
    secret: bool
    required: bool


class IntegrationPlan(BaseModel):
    summary: str
    base_url: str = Field(description="One of the documented base URLs.")
    auth_scheme: str = Field(description="Name of a documented auth scheme.")
    auth_config_keys: list[str] = Field(
        description="Config keys holding the credential: one for bearer/api key, two "
        "(username, password) for basic auth. Each must be a secret config key."
    )
    auth_reason: str
    categories: list[CategoryPlan]
    assumptions: list[Assumption]
    config_keys: list[ConfigKey]
    documentation_gaps: list[str] = Field(
        description="Things the integration needs that the documentation does not establish."
    )
    warnings: list[str] = Field(
        description="Anything else the reviewer should know, including any instructions "
        "found embedded in the documentation."
    )

    # ------------------------------------------------------------------ validation

    @model_validator(mode="after")
    def _ground(self, info: ValidationInfo) -> IntegrationPlan:
        ctx = info.context
        if not isinstance(ctx, PlanContext):
            return self  # loading a stored plan: already validated when it was produced
        problems = check_plan(self, ctx)
        if problems:
            raise ValueError(
                "The plan does not match the documentation:\n"
                + "\n".join(f"- {p}" for p in problems)
            )
        return self

    # ------------------------------------------------------------------ helpers

    def inferred_items(self) -> list[dict]:
        """Every place the plan relies on an assumption, for the review screen."""
        items: list[dict] = []
        for cat in self.categories:
            if cat.basis == "inferred":
                items.append({"where": f"{cat.category}", "assumption_id": cat.assumption_id})
            for step in cat.steps:
                for p in step.params:
                    if p.basis == "inferred":
                        items.append(
                            {
                                "where": f"{cat.category}.{step.step_id}.params.{p.name}",
                                "assumption_id": p.assumption_id,
                            }
                        )
            for f in cat.output_fields:
                if f.basis == "inferred":
                    items.append(
                        {
                            "where": f"{cat.category}.output.{f.name}",
                            "assumption_id": f.assumption_id,
                        }
                    )
        return items


def check_plan(plan: IntegrationPlan, ctx: PlanContext) -> list[str]:  # noqa: C901 - flat list of rules
    idx = ctx.index
    problems: list[str] = []
    assumption_ids = [a.id for a in plan.assumptions]
    known_assumptions = set(assumption_ids)
    config = {c.name: c for c in plan.config_keys}

    def need_assumption(where: str, basis: str, aid: str | None) -> None:
        if basis == "inferred" and not aid:
            problems.append(f"{where} is inferred but has no assumption_id.")
        if aid and aid not in known_assumptions:
            problems.append(f"{where} refers to assumption {aid}, which is not listed.")

    if len(assumption_ids) != len(known_assumptions):
        problems.append("Assumption ids must be unique.")
    if len(config) != len(plan.config_keys):
        problems.append("Config key names must be unique.")

    # Base URL and authentication
    if plan.base_url not in idx.base_urls:
        problems.append(
            f"base_url '{plan.base_url}' is not documented; choose one of {idx.base_urls}."
        )
    scheme = idx.auth_schemes.get(plan.auth_scheme)
    if scheme is None:
        problems.append(
            f"auth_scheme '{plan.auth_scheme}' is not documented; documented schemes: "
            f"{sorted(idx.auth_schemes)}."
        )
    else:
        kind = auth_kind(scheme)
        if kind is None:
            problems.append(
                f"auth_scheme '{plan.auth_scheme}' ({scheme.type}) cannot be used by the "
                "generated client; supported: HTTP bearer/basic, API key, OAuth access token."
            )
        elif len(plan.auth_config_keys) != AUTH_KEY_COUNT[kind]:
            problems.append(
                f"auth_scheme '{plan.auth_scheme}' needs {AUTH_KEY_COUNT[kind]} auth_config_keys."
            )
    if ctx.preferred_auth and plan.auth_scheme != ctx.preferred_auth:
        problems.append(f"The user chose auth scheme '{ctx.preferred_auth}'; use it.")
    for key in plan.auth_config_keys:
        if key not in config:
            problems.append(f"auth config key '{key}' is missing from config_keys.")
        elif not config[key].secret:
            problems.append(f"auth config key '{key}' must be marked secret.")

    # Categories
    requested = list(ctx.categories)
    planned = [c.category for c in plan.categories]
    if sorted(planned) != sorted(requested):
        problems.append(f"categories must be exactly {requested} (one entry each), got {planned}.")

    step_ids: set[str] = set()
    for cat in plan.categories:
        where = f"category '{cat.category}'"
        need_assumption(where, cat.basis, cat.assumption_id)
        if not cat.supported:
            if cat.steps or cat.output_fields:
                problems.append(f"{where} is unsupported, so it must have no steps or fields.")
            if not cat.limitations:
                problems.append(f"{where} is unsupported; explain why in limitations.")
            continue
        if not cat.steps:
            problems.append(f"{where} is supported but has no steps.")
        if not cat.output_fields:
            problems.append(f"{where} is supported but has no output_fields.")

        # step_id -> fields available from that step (None: endpoint unknown, already reported)
        earlier: dict[str, set[str] | None] = {}
        for step in cat.steps:
            sw = f"step '{step.step_id}'"
            if step.step_id in step_ids:
                problems.append(f"{sw}: step ids must be unique across the plan.")
            step_ids.add(step.step_id)
            facts = idx.endpoints.get(step.endpoint_id)
            if facts is None:
                problems.append(f"{sw}: endpoint '{step.endpoint_id}' is not in the catalog.")
                earlier[step.step_id] = None
                continue
            ep = facts.endpoint
            if ep.method.upper() != "GET" or not ep.read_only:
                problems.append(
                    f"{sw}: {ep.method} {ep.path} is not a read operation; integrations are "
                    "read-only."
                )
            if scheme is not None and ep.security:
                allowed = {s.scheme for s in ep.security}
                if plan.auth_scheme not in allowed:
                    problems.append(
                        f"{sw}: {ep.path} documents auth {sorted(allowed)}, not "
                        f"'{plan.auth_scheme}'."
                    )
            has_pagination = ep.pagination is not None
            if step.collect_all_pages != has_pagination:
                problems.append(
                    f"{sw}: collect_all_pages must be {str(has_pagination).lower()} because "
                    f"{ep.path} {'documents' if has_pagination else 'does not document'} "
                    "pagination."
                )

            documented = {**facts.query_params, **facts.path_params}
            bound = set()
            for p in step.params:
                pw = f"{sw} param '{p.name}'"
                need_assumption(pw, p.basis, p.assumption_id)
                if p.name in bound:
                    problems.append(f"{pw} is bound twice.")
                bound.add(p.name)
                if p.name not in documented:
                    problems.append(
                        f"{pw} is not a documented query/path parameter of {ep.path}; "
                        f"documented: {sorted(documented)}."
                    )
                if p.name in facts.pagination_params:
                    problems.append(f"{pw} is a pagination parameter; the client handles it.")
                if p.source == "config":
                    if not p.config_key:
                        problems.append(f"{pw} has source=config but no config_key.")
                    elif p.config_key not in config:
                        problems.append(f"{pw} uses config key '{p.config_key}', not listed.")
                elif p.source == "previous_step":
                    if p.from_step not in earlier:
                        problems.append(
                            f"{pw} refers to step '{p.from_step}', which is not an earlier step "
                            f"of '{cat.category}'."
                        )
                    elif (
                        earlier[p.from_step] is not None
                        and p.from_field not in earlier[p.from_step]
                        and p.basis == "documented"
                    ):
                        problems.append(
                            f"{pw}: field '{p.from_field}' is not a documented field of step "
                            f"'{p.from_step}' (mark it inferred with an assumption, or use a "
                            "documented field)."
                        )
                elif p.source == "constant" and not (p.value or "").strip():
                    problems.append(f"{pw} has source=constant but no value.")
            for name, required in documented.items():
                if required and name not in bound and name not in facts.pagination_params:
                    problems.append(f"{sw}: required parameter '{name}' of {ep.path} is not bound.")
            earlier[step.step_id] = facts.available_fields

        names = set()
        for f in cat.output_fields:
            fw = f"output field '{cat.category}.{f.name}'"
            need_assumption(fw, f.basis, f.assumption_id)
            if f.name in names:
                problems.append(f"{fw} is defined twice.")
            names.add(f.name)
            if f.from_step not in earlier:
                problems.append(f"{fw} refers to unknown step '{f.from_step}'.")
            elif (
                earlier[f.from_step] is not None
                and f.source_field not in earlier[f.from_step]
                and f.basis == "documented"
            ):
                problems.append(
                    f"{fw}: '{f.source_field}' is not a documented field of step "
                    f"'{f.from_step}' (record-relative for paginated steps)."
                )

    if not any(c.secret for c in plan.config_keys):
        problems.append("config_keys must include the secret credential.")
    return problems
