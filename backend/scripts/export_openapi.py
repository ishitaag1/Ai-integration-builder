"""Write the API's OpenAPI schema (used to generate the frontend's TypeScript types).

Usage: python scripts/export_openapi.py ../frontend/lib/openapi.json
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

os.environ.setdefault("DATABASE_URL", "sqlite://")

from app.main import create_app  # noqa: E402


def _refs(node, found: set[str]) -> None:
    if isinstance(node, dict):
        ref = node.get("$ref")
        if isinstance(ref, str) and ref.startswith("#/components/schemas/"):
            found.add(ref.rsplit("/", 1)[1])
        for value in node.values():
            _refs(value, found)
    elif isinstance(node, list):
        for value in node:
            _refs(value, found)


def mark_response_fields_required(schema: dict) -> None:
    """Responses always include every field (defaults are serialized), but Pydantic omits
    fields with ``default_factory`` from ``required``. Mark all fields of schemas that are
    never used as request input as required, so generated client types are exact."""
    components = schema["components"]["schemas"]
    inputs: set[str] = set()
    for ops in schema["paths"].values():
        for op in ops.values():
            _refs(op.get("requestBody", {}), inputs)
    # Close over nested references of input schemas.
    pending = list(inputs)
    while pending:
        nested: set[str] = set()
        _refs(components.get(pending.pop(), {}), nested)
        for name in nested - inputs:
            inputs.add(name)
            pending.append(name)
    for name, component in components.items():
        if name not in inputs and "properties" in component:
            component["required"] = sorted(component["properties"])


def main() -> None:
    out = Path(sys.argv[1] if len(sys.argv) > 1 else "openapi.json")
    schema = create_app().openapi()
    mark_response_fields_required(schema)
    out.write_text(json.dumps(schema, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    print(f"wrote {out}")


if __name__ == "__main__":
    main()
