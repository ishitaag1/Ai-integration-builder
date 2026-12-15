"""JSON Schema helpers for structured outputs.

Both providers constrain output with a JSON Schema in "strict" form: every object closed
(``additionalProperties: false``) and, for OpenAI, every property listed as required (optional
values are expressed as nullable). Constraint keywords that strict modes may not enforce
(lengths, ranges, patterns) are moved into the description so the model still sees them;
Pydantic validation afterwards enforces them for real.
"""

from __future__ import annotations

import copy
from typing import Any

from pydantic import BaseModel

_CONSTRAINT_KEYS = (
    "minLength",
    "maxLength",
    "minimum",
    "maximum",
    "exclusiveMinimum",
    "exclusiveMaximum",
    "pattern",
    "minItems",
    "maxItems",
    "uniqueItems",
    "multipleOf",
    "format",
)
_DROP_KEYS = ("default", "examples", "title")


class OpenSchemaError(ValueError):
    """An AI output schema contains a free-form object, which strict modes cannot express."""


def find_open_objects(schema: dict, path: str = "$") -> list[str]:
    """Paths of object schemas with no declared properties (e.g. ``dict[str, Any]``).

    Strict structured-output modes close every object, so such a field could only ever be
    ``{}``. AI output models must use explicit fields or lists of key/value items instead.
    """
    found: list[str] = []
    defs = schema.get("$defs", {})

    def walk(node: Any, p: str) -> None:
        if isinstance(node, dict):
            is_object = node.get("type") == "object" or "additionalProperties" in node
            if is_object and not node.get("properties") and "$ref" not in node:
                found.append(p)
            for key, value in node.items():
                if key == "$defs":
                    continue
                walk(value, f"{p}.{key}")
        elif isinstance(node, list):
            for i, value in enumerate(node):
                walk(value, f"{p}[{i}]")

    walk({k: v for k, v in schema.items() if k != "$defs"}, path)
    for name, d in defs.items():
        walk(d, f"$defs.{name}")
    return found


def assert_closed_schema(model: type[BaseModel]) -> None:
    open_paths = find_open_objects(model.model_json_schema())
    if open_paths:
        raise OpenSchemaError(
            f"{model.__name__} has free-form object fields at {open_paths}; "
            "use explicit fields for AI output schemas."
        )


def to_openai_strict_schema(model: type[BaseModel]) -> dict:
    """Pydantic model -> OpenAI strict JSON schema (all properties required, objects closed)."""
    schema = copy.deepcopy(model.model_json_schema())

    def fix(node: Any) -> Any:
        if isinstance(node, list):
            return [fix(v) for v in node]
        if not isinstance(node, dict):
            return node
        node = {k: v for k, v in node.items() if k not in _DROP_KEYS}
        notes = [f"{k}: {node.pop(k)}" for k in _CONSTRAINT_KEYS if k in node]
        if notes:
            desc = node.get("description")
            node["description"] = (f"{desc}\n\n" if desc else "") + "{" + ", ".join(notes) + "}"
        if "$ref" in node and len(node) > 1:
            # Strict mode rejects siblings next to $ref.
            node = {"$ref": node["$ref"]}
        for key in ("properties", "$defs"):
            if key in node:
                node[key] = {k: fix(v) for k, v in node[key].items()}
        for key in ("items", "anyOf", "oneOf", "allOf"):
            if key in node:
                node[key] = fix(node[key])
        if node.get("type") == "object" or "properties" in node:
            node["additionalProperties"] = False
            node["required"] = list(node.get("properties", {}).keys())
        return node

    return fix(schema)
