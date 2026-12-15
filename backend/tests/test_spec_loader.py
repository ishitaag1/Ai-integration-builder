from __future__ import annotations

import pytest

from app.docs.spec_loader import SpecParseError, load_openapi
from tests.fixtures import sample_spec_bytes


def test_loads_json_openapi():
    spec = load_openapi(sample_spec_bytes(), "application/json", "https://x.test/openapi.json")
    assert spec is not None
    assert spec.format == "json"
    assert spec.spec_version == "3.1.0"


def test_loads_yaml_openapi():
    body = b"openapi: 3.0.3\ninfo:\n  title: T\n  version: '1'\npaths:\n  /a:\n    get: {}\n"
    spec = load_openapi(body, "application/yaml", "https://x.test/openapi.yaml")
    assert spec is not None and spec.format == "yaml" and spec.spec_version == "3.0.3"


def test_recognises_swagger_2():
    body = b'{"swagger": "2.0", "info": {"title": "T", "version": "1"}, "paths": {}}'
    spec = load_openapi(body, "application/json", "https://x.test/swagger.json")
    assert spec is not None and spec.spec_version == "2.0"


def test_yaml_alias_bomb_is_rejected():
    bomb = b"""openapi: 3.0.0
a: &a ["x","x","x","x","x","x","x","x","x"]
b: &b [*a,*a,*a,*a,*a,*a,*a,*a,*a]
c: &c [*b,*b,*b,*b,*b,*b,*b,*b,*b]
paths: {}
"""
    with pytest.raises(SpecParseError, match="aliases"):
        load_openapi(bomb, "application/yaml", "https://x.test/openapi.yaml")


def test_yaml_python_tags_are_rejected():
    body = b"openapi: 3.0.0\npaths: !!python/object/apply:os.system ['echo hi']\n"
    with pytest.raises(SpecParseError):
        load_openapi(body, "application/yaml", "https://x.test/openapi.yaml")


@pytest.mark.parametrize(
    ("body", "ctype"),
    [
        (b"<html><body>Docs</body></html>", "text/html"),
        (b"# Heading\n\nSome markdown text", "text/markdown"),
        (b'{"hello": "world"}', "application/json"),  # JSON but not OpenAPI
        (b'{"openapi": "3.1.0", "info": {}}', "application/json"),  # no paths
        (b'{"openapi": "4.0", "paths": {}}', "application/json"),  # unknown major version
    ],
)
def test_non_specs_return_none(body, ctype):
    assert load_openapi(body, ctype, "https://x.test/doc") is None


def test_malformed_json_raises():
    with pytest.raises(SpecParseError):
        load_openapi(b'{"openapi": "3.1.0", "paths": ', "application/json", "https://x.test/o.json")


def test_deeply_nested_json_raises_cleanly():
    body = b"[" * 100_000 + b"]" * 100_000
    with pytest.raises(SpecParseError):
        load_openapi(body, "application/json", "https://x.test/o.json")
