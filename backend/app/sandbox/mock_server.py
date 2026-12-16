"""Mock API server for the sandbox (standard library only; runs in its own container).

Usage: python mock_server.py FIXTURES_JSON SCENARIO

Serves only the planned endpoints, from fixtures built on the host. Every request is
logged to stdout as one JSON line, which the host uses as the trusted record of what the
generated integration actually did. Credentials are compared, never logged.

Scenarios: normal | rate_limit (first call to each endpoint gets 429) |
           server_error (always 500) | unauthorized (always 401)
"""

from __future__ import annotations

import base64
import hmac
import json
import os
import re
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlencode, urlsplit

PORT = int(os.environ.get("MOCK_PORT", "8080"))


def _set_path(data: dict, dotted: str, value) -> None:
    parts = dotted.split(".")
    for part in parts[:-1]:
        nxt = data.get(part)
        if not isinstance(nxt, dict):
            nxt = {}
            data[part] = nxt
        data = nxt
    data[parts[-1]] = value


class MockApi:
    def __init__(self, fixtures: dict, scenario: str):
        self.fixtures = fixtures
        self.scenario = scenario
        self.routes = [
            (eid, ep, re.compile(ep["path_regex"])) for eid, ep in fixtures["endpoints"].items()
        ]
        self.rate_limited: set[str] = set()

    def auth_ok(self, headers, query: dict) -> bool:
        auth = self.fixtures["auth"]
        values = auth["values"]
        kind = auth["kind"]
        if kind == "bearer":
            expected = f"Bearer {values[0]}"
            return hmac.compare_digest(headers.get("Authorization", ""), expected)
        if kind == "basic":
            raw = base64.b64encode(f"{values[0]}:{values[1]}".encode()).decode()
            return hmac.compare_digest(headers.get("Authorization", ""), f"Basic {raw}")
        if kind == "api_key":
            name = auth["api_key_name"]
            if auth["api_key_location"] == "header":
                got = headers.get(name, "")
            else:
                got = (query.get(name) or [""])[0]
            return hmac.compare_digest(got, values[0])
        return False

    def credential_params(self) -> set[str]:
        auth = self.fixtures["auth"]
        if auth["kind"] == "api_key" and auth["api_key_location"] == "query":
            return {auth["api_key_name"]}
        return set()

    def handle(self, method: str, raw_path: str, headers, host: str):
        url = urlsplit(raw_path)
        query = parse_qs(url.query, keep_blank_values=True)
        entry = {
            "event": "request",
            "method": method,
            "path": url.path,
            "endpoint_id": None,
            # Credential parameters (api key in query) are never logged.
            "query": {k: v for k, v in query.items() if k not in self.credential_params()},
            "auth_ok": self.auth_ok(headers, query),
            "unknown_params": [],
            "missing_required": [],
            "page": None,
            "items": None,
        }
        match = next(((eid, ep, m) for eid, ep, r in self.routes if (m := r.match(url.path))), None)
        if match is None:
            return self.reply(entry, 404, {"title": "Not Found", "message": "Unknown path"})
        eid, ep, _ = match
        entry["endpoint_id"] = eid
        if method != ep["method"]:
            return self.reply(entry, 405, {"title": "Method Not Allowed"})
        allowed = set(ep["query_params"]) | self.credential_params()
        entry["unknown_params"] = sorted(k for k in query if k not in allowed)
        entry["missing_required"] = sorted(
            k for k in ep["required_query_params"] if not query.get(k)
        )
        if self.scenario == "unauthorized" or not entry["auth_ok"]:
            return self.reply(entry, 401, {"title": "Unauthenticated", "message": "Bad token"})
        if self.scenario == "server_error":
            return self.reply(entry, 500, {"title": "Internal Server Error"})
        if self.scenario == "rate_limit" and eid not in self.rate_limited:
            self.rate_limited.add(eid)
            return self.reply(
                entry,
                429,
                {"title": "Too Many Requests"},
                {"Retry-After": "1", "X-RateLimit-Remaining": "0"},
            )
        if entry["unknown_params"] or entry["missing_required"]:
            return self.reply(entry, 400, {"title": "Invalid Argument"})
        if "pages" not in ep:
            body = ep["body"]
            entry["items"] = len(body) if isinstance(body, list) else None
            return self.reply(entry, 200, body)
        return self.paginated(entry, ep, url.path, query, host)

    def paginated(self, entry, ep, path, query, host):
        pg = ep["pagination"]
        token = self.fixtures["page_two_token"]
        style = pg["style"]
        page = 1
        if style == "cursor" and pg.get("token_param") in query:
            if query[pg["token_param"]][0] != token:
                return self.reply(entry, 400, {"title": "Invalid page token"})
            page = 2
        elif style == "page" and pg.get("page_param") in query:
            page = int(query[pg["page_param"]][0] or 1)
        elif style == "offset" and pg.get("offset_param") in query:
            page = 2 if int(query[pg["offset_param"]][0] or 0) > 0 else 1
        if page > 2:
            body = json.loads(json.dumps(ep["pages"][1]))
            _set_path(body, pg["items_field"], [])
        else:
            body = json.loads(json.dumps(ep["pages"][page - 1]))
        entry["page"] = page
        items = body
        for part in pg["items_field"].split("."):
            items = items.get(part, []) if isinstance(items, dict) else []
        entry["items"] = len(items)
        headers = {}
        if page == 1:
            nxt = {k: v[0] for k, v in query.items()}
            if style == "cursor":
                nxt[pg["token_param"]] = token
                if pg.get("next_token_field"):
                    _set_path(body, pg["next_token_field"], token)
            elif style == "page":
                nxt[pg["page_param"]] = "2"
            elif style == "offset":
                nxt[pg["offset_param"]] = str(entry["items"])  # offset of the first page-2 item
            next_url = f"http://{host}{path}?{urlencode(nxt)}"
            if pg.get("next_url_field"):
                _set_path(body, pg["next_url_field"], next_url)
            if style == "link_header":
                headers["Link"] = f'<{next_url}>; rel="next"'
        return self.reply(entry, 200, body, headers)

    def reply(self, entry, status, body, headers=None):
        entry["status"] = status
        print(json.dumps(entry, sort_keys=True), flush=True)
        return status, body, headers or {}


def main() -> None:
    fixtures = json.load(open(sys.argv[1], encoding="utf-8"))  # noqa: SIM115
    api = MockApi(fixtures, sys.argv[2])

    class Handler(BaseHTTPRequestHandler):
        def _serve(self):
            status, body, headers = api.handle(
                self.command, self.path, self.headers, self.headers.get("Host", "mock")
            )
            data = json.dumps(body).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            for k, v in headers.items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(data)

        do_GET = do_POST = do_PUT = do_PATCH = do_DELETE = _serve  # noqa: N815

        def log_message(self, *args):  # silence default access log (it may contain URLs)
            pass

    server = ThreadingHTTPServer(("0.0.0.0", PORT), Handler)  # noqa: S104 - container only
    print(json.dumps({"event": "ready", "scenario": api.scenario}), flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
