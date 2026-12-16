"""Drive one integration through the whole pipeline over the real HTTP API.

    .venv\\Scripts\\python scripts/e2e_calendly.py                    # new Calendly integration
    .venv\\Scripts\\python scripts/e2e_calendly.py --integration ID   # resume where it stopped

Nothing here is simulated: the backend uses the configured AI provider and the Docker
sandbox. The script stops at every point that needs a person:

* plan review: it prints the plan and its assumptions and asks you to type "yes"
  (non-interactive runs stop and tell you to review it in the UI);
* deployment: it only *requests* deployment. A different person must approve it in the UI.

Exit codes: 0 finished or waiting for a person, 1 a stage failed, 2 blocked by missing
configuration (AI credentials, Docker).
"""

from __future__ import annotations

import argparse
import sys
import time

import httpx

CALENDLY_DOCS = "https://developer.calendly.com/api-docs/4b402d5ab3edd-calendly-developer"
BUSY = {"analyzing", "planning", "generating", "validating", "testing", "correcting"}
TERMINAL_WAIT = {"plan_review", "ready_for_approval", "deployed"}


class Stop(Exception):
    def __init__(self, code: int, message: str):
        super().__init__(message)
        self.code = code


def log(tag: str, message: str) -> None:
    print(f"[{tag:^7}] {message}", flush=True)


class Studio:
    def __init__(self, base_url: str, actor: str, timeout: float = 60):
        self.http = httpx.Client(base_url=base_url, timeout=timeout, headers={"X-Actor": actor})

    def request(self, method: str, path: str, **kw) -> httpx.Response:
        for _ in range(5):
            r = self.http.request(method, path, **kw)
            if r.status_code != 429:
                return r
            wait = float(r.headers.get("Retry-After", "5"))
            log("wait", f"rate limited; retrying in {wait:.0f}s")
            time.sleep(wait)
        return r

    def get(self, path: str, **kw):
        r = self.request("GET", path, **kw)
        if r.status_code == 404:
            return None
        r.raise_for_status()
        return r.json()

    def post(self, path: str, json: dict | None = None, ok=(200, 201, 202)) -> dict:
        r = self.request("POST", path, json=json)
        if r.status_code not in ok:
            detail = (
                r.json().get("detail")
                if r.headers.get("content-type", "").startswith("application/json")
                else r.text
            )
            code = 2 if r.status_code == 503 else 1
            raise Stop(code, f"POST {path} -> {r.status_code}: {detail}")
        return r.json()


def preflight(s: Studio) -> None:
    health = s.get("/api/health")
    log("check", f"backend: {health.get('status')} (database ok: {health['database']['ok']})")
    for p in s.get("/api/ai/providers"):
        state = {True: "configured", None: "unknown until used", False: "not configured"}
        log(
            "check",
            f"AI provider {p['name']}: {state.get(p['configured'])}"
            f"{' (default)' if p.get('default') else ''}, model {p.get('model') or '-'}",
        )
    sandbox = s.get("/api/sandbox/status")
    if sandbox["available"]:
        log("check", f"sandbox: Docker {sandbox.get('docker_version')}")
    else:
        log("warn", f"sandbox unavailable: {sandbox.get('message')}")


def wait_while_busy(s: Studio, iid: str, timeout: float) -> dict:
    start, last = time.time(), None
    while True:
        integ = s.get(f"/api/integrations/{iid}")
        if integ["status"] != last:
            log("status", integ["status"])
            last = integ["status"]
        if integ["status"] not in BUSY:
            return integ
        if time.time() - start > timeout:
            raise Stop(1, f"still {integ['status']} after {timeout:.0f}s")
        time.sleep(2)


def review_plan(s: Studio, iid: str, interactive: bool, ui: str) -> None:
    plan = s.get(f"/api/integrations/{iid}/plan")
    body = plan["plan"]
    log("plan", f"version {plan['version']} by {plan['ai_provider']} ({plan['ai_model']})")
    print(f"\n  {body['summary']}\n")
    for cat in body["categories"]:
        if not cat["supported"]:
            print(f"  - {cat['category']}: NOT SUPPORTED by the documented API")
            continue
        steps = ", ".join(st["endpoint_id"] for st in cat["steps"])
        print(f"  - {cat['category']} [{cat['basis']}]: {steps}")
        for f in cat["output_fields"]:
            print(f"      {f['name']:<16} <- {f['from_step']}.{f['source_field']} [{f['basis']}]")
    for gap in body.get("documentation_gaps", []):
        print(f"  ! gap: {gap}")
    assumptions = body.get("assumptions", [])
    for a in assumptions:
        print(f"  ? {a['id']}: {a['statement']}\n      risk if wrong: {a['risk']}")
    print()
    if not interactive:
        raise Stop(
            0,
            f"Plan waiting for review. Approve or reject it at {ui}/configure, "
            f"then rerun with --integration {iid}.",
        )
    ids = [a["id"] for a in assumptions]
    prompt = (
        f"Approve plan v{plan['version']}"
        + (f" and accept assumptions {', '.join(ids)}" if ids else "")
        + "? Type yes: "
    )
    if input(prompt).strip().lower() != "yes":
        raise Stop(0, f"Not approved. Reject it with feedback at {ui}/configure.")
    s.post(
        f"/api/integrations/{iid}/plans/{plan['version']}/approve",
        {"accepted_assumptions": ids, "note": "Approved from e2e_calendly.py"},
    )
    log("plan", "approved")


def report_checks(s: Studio, iid: str) -> None:
    v = s.get(f"/api/integrations/{iid}/validation")
    if v:
        log(
            "valid",
            f"code v{v['artifact_version']}: passed={v['passed']} "
            f"({v['errors']} errors, {v['warnings']} warnings)",
        )
        for c in v["checks"]:
            for f in c["findings"][:5]:
                where = f"{f.get('file')}:{f.get('line')}" if f.get("file") else ""
                print(f"      {c['tool']}/{f['rule']} {where} {f['message']}")
    t = s.get(f"/api/integrations/{iid}/test-results")
    if t:
        log(
            "sandbox",
            f"code v{t['artifact_version']}: passed={t['passed']} "
            f"mode={t['mode']} docker={t['docker_version']}",
        )
        for job in t["jobs"]:
            failed = [c for c in job["checks"] if not c["passed"]]
            print(
                f"      {'PASS' if job['passed'] else 'FAIL'} {job['job']} "
                f"({len(job['checks'])} checks, {job['requests']} requests)"
            )
            for c in failed:
                print(f"           {c['name']}: {c['message']}")


def run(args) -> int:
    alice = Studio(args.base_url, args.actor)
    preflight(alice)
    provider = {"provider": args.provider}

    iid = args.integration
    if not iid:
        created = alice.post(
            "/api/integrations",
            {"name": args.name, "app_name": "Calendly", "doc_url": args.doc_url},
        )
        iid = created["id"]
        log("create", f"integration {iid}")
    ui = f"{args.ui_url}/integrations/{iid}"
    log("ui", ui)

    fixes = 0
    retried = False
    for _ in range(40):  # each pass advances one stage; bounded so it can never loop forever
        integ = wait_while_busy(alice, iid, args.timeout)
        st = integ["status"]
        if st == "draft":
            alice.post(f"/api/integrations/{iid}/analyze")
        elif st == "analyzed":
            spec = alice.get(f"/api/integrations/{iid}/spec", params={"view": "summary"})
            log(
                "spec",
                f"{spec['spec'].get('api_title')}: {len(spec['spec']['endpoints'])} endpoints, "
                f"{len(spec['spec']['auth_schemes'])} auth schemes, "
                f"{len(spec['spec'].get('gaps', []))} gaps",
            )
            r = alice.request(
                "PUT",
                f"/api/integrations/{iid}/config",
                json={
                    "data_categories": args.categories,
                    "auth_scheme": None,
                    "language": "python",
                    "read_only": True,
                },
            )
            if r.status_code != 200:
                raise Stop(1, f"config rejected: {r.text}")
            log("config", f"categories {args.categories}, read-only")
        elif st == "configured":
            started = alice.post(f"/api/integrations/{iid}/plan", {**provider, "feedback": None})
            log("plan", f"planning with {started['provider']} ({started['model']})")
        elif st == "plan_review":
            review_plan(alice, iid, sys.stdin.isatty() and not args.no_input, ui)
        elif st == "plan_approved":
            started = alice.post(f"/api/integrations/{iid}/generate", provider)
            log("code", f"generating with {started.get('provider')} ({started.get('model')})")
        elif st == "generated":
            alice.post(f"/api/integrations/{iid}/validate")
        elif st == "validated":
            log("valid", "static validation passed")
            if not alice.get("/api/sandbox/status")["available"]:
                raise Stop(
                    2, "Static validation passed; sandbox tests need Docker Desktop running."
                )
            alice.post(f"/api/integrations/{iid}/test")
        elif st in ("validation_failed", "test_failed"):
            report_checks(alice, iid)
            if fixes >= args.max_fixes:
                raise Stop(
                    1,
                    f"{st}: {integ['last_error']}. Review it at {ui}/testing "
                    "(use --max-fixes N to let the AI attempt corrections).",
                )
            fixes += 1
            log("fix", f"AI correction attempt {fixes}")
            alice.post(f"/api/integrations/{iid}/fix", provider)
        elif st == "ready_for_approval":
            report_checks(alice, iid)
            readiness = alice.get(f"/api/integrations/{iid}/deployment/readiness")
            for c in readiness["checks"]:
                mark = "ok" if c["passed"] else ("BLOCK" if c["blocking"] else "note")
                print(f"      [{mark}] {c['message']}")
            deployments = alice.get(f"/api/integrations/{iid}/deployments") or []
            pending = [d for d in deployments if d["status"] == "pending_approval"]
            if not pending and readiness["ready"]:
                alice.post(
                    f"/api/integrations/{iid}/deployments",
                    {"notes": "Requested from e2e_calendly.py"},
                )
                log("deploy", f"deployment requested by {args.actor}")
            raise Stop(
                0,
                f"Waiting for a second person to approve the deployment at {ui}/deploy "
                "(switch the demo identity to Bob).",
            )
        elif st == "deployed":
            active = next(
                (d for d in alice.get(f"/api/integrations/{iid}/deployments") if d["active"]), None
            )
            if active:
                log(
                    "deploy",
                    f"code v{active['artifact_version']} live, approved by "
                    f"{active['approved_by']}; release {active['release_path']}",
                )
            return 0
        elif st == "failed" and not retried:
            # Retry the stage that failed once per run (e.g. after credentials were added).
            retried = True
            runs = alice.get(f"/api/integrations/{iid}/runs", params={"limit": 1}) or []
            kind = runs[0]["kind"] if runs else "analysis"
            log("retry", f"last {kind} run failed: {integ['last_error']}; retrying it once")
            if kind == "analysis":
                alice.post(f"/api/integrations/{iid}/analyze")
            elif kind == "planning":
                alice.post(f"/api/integrations/{iid}/plan", {**provider, "feedback": None})
            elif kind == "generation":
                alice.post(f"/api/integrations/{iid}/generate", provider)
            else:
                alice.post(f"/api/integrations/{iid}/validate")
        elif st == "failed":
            error = integ["last_error"] or "unknown error"
            # Missing credentials is a setup problem, not a pipeline failure.
            raise Stop(2 if "not_configured" in error else 1, f"failed: {error}")
        else:
            raise Stop(1, f"unexpected status {st}")
    raise Stop(1, "too many steps; stopping")


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    p.add_argument("--base-url", default="http://localhost:8000")
    p.add_argument("--ui-url", default="http://localhost:3000")
    p.add_argument("--doc-url", default=CALENDLY_DOCS)
    p.add_argument("--name", default="Calendly users and usage (e2e)")
    p.add_argument("--integration", help="resume an existing integration by id")
    p.add_argument("--categories", nargs="+", default=["users", "usage"])
    p.add_argument("--provider", choices=["anthropic", "openai"], default=None)
    p.add_argument("--actor", default="alice@example.com", help="who requests (never approves)")
    p.add_argument("--max-fixes", type=int, default=0, help="AI correction attempts (max 3)")
    p.add_argument("--timeout", type=float, default=1800, help="seconds to wait per stage")
    p.add_argument("--no-input", action="store_true", help="never prompt; stop at plan review")
    args = p.parse_args()
    try:
        return run(args)
    except Stop as stop:
        log({0: "waiting", 1: "FAILED", 2: "BLOCKED"}[stop.code], str(stop))
        return stop.code
    except httpx.ConnectError:
        log("FAILED", f"cannot reach the backend at {args.base_url}; start it first")
        return 1


if __name__ == "__main__":
    sys.exit(main())
