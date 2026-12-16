"""Shared fixtures for planning and code generation tests: the real Calendly spec (parsed
from the vendor's OpenAPI files in step 2) and a correct reference plan and modules."""

from __future__ import annotations

import gzip
import json
from functools import cache
from pathlib import Path

from app.planning.context import PlanContext, SpecIndex
from app.planning.schemas import IntegrationPlan
from app.schemas.api_spec import ApiSpec

DATA = Path(__file__).parent / "data"
CATEGORIES = ["users", "usage"]


@cache
def calendly_spec_json() -> dict:
    return json.loads(gzip.decompress((DATA / "calendly_apispec.json.gz").read_bytes()))


def calendly_spec() -> ApiSpec:
    return ApiSpec.model_validate(calendly_spec_json())


def calendly_index() -> SpecIndex:
    return SpecIndex.build(calendly_spec())


def plan_json() -> dict:
    return json.loads((DATA / "calendly_plan.json").read_text(encoding="utf-8"))


def plan_context(**kw) -> PlanContext:
    return PlanContext(index=calendly_index(), categories=kw.pop("categories", CATEGORIES), **kw)


def reference_plan() -> IntegrationPlan:
    return IntegrationPlan.model_validate(plan_json(), context=plan_context())


def reference_module(category: str) -> dict:
    ref = DATA / "reference_modules"
    return {
        "module_code": (ref / f"{category}.py").read_text(encoding="utf-8"),
        "test_code": (ref / f"test_{category}.py").read_text(encoding="utf-8"),
        "notes": [f"reference module for {category}"],
    }
