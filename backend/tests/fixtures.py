"""Test fixtures: a synthetic OpenAPI document modelled on structures observed in the real
Calendly spec (bearer schemes, ``collection`` + ``pagination`` list envelopes, cursor
``page_token``/``count`` parameters), plus deliberate edge cases. Not a copy of any vendor spec.
"""

from __future__ import annotations

import copy
import hashlib
import json

from app.docs.safe_fetch import FetchError, FetchResult

PAGINATION = {
    "type": "object",
    "properties": {
        "count": {"type": "integer"},
        "next_page": {"type": ["string", "null"], "format": "uri"},
        "next_page_token": {"type": ["string", "null"]},
    },
}

_SPEC = {
    "openapi": "3.1.0",
    "info": {"title": "Example Scheduling API", "version": "2.0.0", "description": "Test API"},
    "servers": [{"url": "https://api.example-sched.test"}],
    "tags": [{"name": "Users", "description": "User records"}, {"name": "Events"}],
    "components": {
        "securitySchemes": {
            "oauth2": {"type": "http", "scheme": "bearer", "description": "OAuth 2.0"},
            "personal_access_token": {"type": "http", "scheme": "bearer"},
            "legacy_key": {"type": "apiKey", "in": "header", "name": "X-Api-Key"},
        },
        "schemas": {
            "Pagination": PAGINATION,
            "User": {
                "type": "object",
                "required": ["uri", "email"],
                "properties": {
                    "uri": {"type": "string", "format": "uri"},
                    "email": {"type": "string", "format": "email"},
                    "name": {"type": ["string", "null"]},
                },
            },
            "Membership": {
                "allOf": [
                    {"type": "object", "properties": {"role": {"type": "string"}}},
                    {
                        "type": "object",
                        "properties": {"user": {"$ref": "#/components/schemas/User"}},
                        "required": ["user"],
                    },
                ]
            },
            "Node": {  # self-referencing schema
                "type": "object",
                "properties": {
                    "id": {"type": "string"},
                    "children": {"type": "array", "items": {"$ref": "#/components/schemas/Node"}},
                },
            },
            "Event": {
                "type": "object",
                "properties": {
                    "uri": {"type": "string"},
                    "start_time": {"type": "string", "format": "date-time"},
                    "external": {"$ref": "other.yaml#/Thing"},
                },
            },
            "Error": {"type": "object", "properties": {"message": {"type": "string"}}},
        },
        "parameters": {
            "PageToken": {"name": "page_token", "in": "query", "schema": {"type": "string"}},
        },
    },
    "paths": {
        "/users/me": {
            "get": {
                "operationId": "get-current-user",
                "tags": ["Users"],
                "summary": "Get current user",
                "security": [{"oauth2": []}],
                "responses": {
                    "200": {
                        "description": "OK",
                        "content": {
                            "application/json": {
                                "schema": {
                                    "type": "object",
                                    "properties": {
                                        "resource": {"$ref": "#/components/schemas/User"}
                                    },
                                }
                            }
                        },
                    },
                    "401": {
                        "description": "Unauthorized",
                        "content": {
                            "application/json": {"schema": {"$ref": "#/components/schemas/Error"}}
                        },
                    },
                },
            }
        },
        "/memberships": {
            "get": {
                "operationId": "list-memberships",
                "tags": ["Users"],
                "security": [{"oauth2": []}],
                "parameters": [
                    {"$ref": "#/components/parameters/PageToken"},
                    {
                        "name": "count",
                        "in": "query",
                        "schema": {"type": "integer", "default": 20, "maximum": 100},
                    },
                    {
                        "name": "organization",
                        "in": "query",
                        "required": True,
                        "schema": {"type": "string"},
                    },
                ],
                "responses": {
                    "200": {
                        "description": "OK",
                        "content": {
                            "application/json": {
                                "schema": {
                                    "type": "object",
                                    "properties": {
                                        "collection": {
                                            "type": "array",
                                            "items": {"$ref": "#/components/schemas/Membership"},
                                        },
                                        "pagination": {"$ref": "#/components/schemas/Pagination"},
                                    },
                                }
                            }
                        },
                    }
                },
            }
        },
        "/events": {
            "parameters": [{"name": "user", "in": "query", "schema": {"type": "string"}}],
            "get": {
                "operationId": "list-events",
                "tags": ["Events"],
                "security": [{"oauth2": []}],
                "parameters": [
                    {"name": "page_token", "in": "query", "schema": {"type": "string"}},
                    {"name": "count", "in": "query", "schema": {"type": "integer"}},
                ],
                "responses": {
                    "200": {
                        "description": "OK",
                        "content": {
                            "application/json": {
                                "schema": {
                                    "type": "object",
                                    "properties": {
                                        "collection": {
                                            "type": "array",
                                            "items": {"$ref": "#/components/schemas/Event"},
                                        },
                                        "pagination": {"$ref": "#/components/schemas/Pagination"},
                                    },
                                }
                            }
                        },
                    }
                },
            },
            "post": {
                "operationId": "create-event",
                "tags": ["Events"],
                "security": [{"personal_access_token": []}],
                "requestBody": {
                    "content": {
                        "application/json": {"schema": {"$ref": "#/components/schemas/Event"}}
                    }
                },
                "responses": {"201": {"description": "Created"}},
            },
        },
        "/locations": {
            "get": {
                "operationId": "list-locations",
                "tags": ["Events"],
                "security": [{"oauth2": []}],
                "responses": {
                    "200": {
                        "description": "OK",
                        "content": {
                            "application/json": {
                                "schema": {
                                    "type": "object",
                                    "properties": {
                                        "collection": {"type": "array", "items": {"type": "string"}}
                                    },
                                }
                            }
                        },
                    }
                },
            }
        },
        "/tree": {
            "get": {
                "operationId": "get-tree",
                "tags": ["Events"],
                "deprecated": True,
                "security": [{"oauth2": []}],
                "responses": {
                    "200": {
                        "description": "OK",
                        "content": {
                            "application/json": {"schema": {"$ref": "#/components/schemas/Node"}}
                        },
                    }
                },
            }
        },
        "/health": {
            "get": {
                "operationId": "health",
                "security": [],
                "responses": {"204": {"description": "No content"}},
            }
        },
    },
}


def sample_spec() -> dict:
    return copy.deepcopy(_SPEC)


def sample_spec_bytes() -> bytes:
    return json.dumps(_SPEC).encode()


RATE_LIMIT_MD = b"""> Example docs preamble mentioning OAuth and rate limits in passing.

# Rate Limits

Requests are limited per user.

## Current Rate Limits

| Plan | Limit |
| --- | --- |
| Paid | 500 requests per user per minute |

## Behavior When Exceeded

The API responds with HTTP 429 and these headers: `X-RateLimit-Limit`,
`X-RateLimit-Remaining`, `X-RateLimit-Reset`.
"""

AUTH_MD = b"""# Authentication

Use a personal access token as a Bearer token in the Authorization header.
"""


class FakeFetcher:
    """Serves canned responses keyed by URL. Unknown URLs return HTTP 404."""

    def __init__(
        self,
        routes: dict[str, tuple[str, bytes]] | None = None,
        redirects: dict[str, str] | None = None,
        errors: dict[str, Exception] | None = None,
    ):
        self.routes = routes or {}
        self.redirects = redirects or {}
        self.errors = errors or {}
        self.calls: list[str] = []

    async def fetch(self, url: str) -> FetchResult:
        self.calls.append(url)
        if url in self.errors:
            raise self.errors[url]
        final = self.redirects.get(url, url)
        if final not in self.routes:
            raise FetchError("http_error", "Server responded with HTTP 404", status_code=404)
        content_type, body = self.routes[final]
        return FetchResult(
            requested_url=url,
            final_url=final,
            status_code=200,
            content_type=content_type,
            content=body,
            sha256=hashlib.sha256(body).hexdigest(),
            redirects=[final] if final != url else [],
        )
