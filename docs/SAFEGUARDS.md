# Safeguards

## Should customers run it in a sandbox first, then production?

**Yes, and the product should make that the only route, not a recommendation.** The
customer should not have to act as a developer. The platform generates, checks, runs and
releases the code. The customer makes the decisions only they can make: what the data
means, which credential to grant, and whether to go live.

Every integration goes through these gates in order. A failed gate stops it, and
nothing skips a gate.

| # | Gate | What it proves | Who decides | Status |
|---|---|---|---|---|
| 1 | **Plan review** | The AI's interpretation is right: which documented endpoints and fields are used, and what was inferred (for example "usage" = scheduled events) | Customer accepts every assumption | Built |
| 2 | **Static checks** | No secrets, no unexpected imports, network, file or process access, only GET calls, template files untouched | Automatic | Built |
| 3 | **Mock sandbox** | The code works: correct endpoints, auth on every call, every page fetched, correct fields and values, handles 429, 401 and 500, never leaks the credential. Runs in an isolated container with no internet and a fake credential. | Automatic | Built (real Docker) |
| 4 | **Vendor sandbox or read-only live check** | The code works against the real API, not just its documentation: real field shapes, real pagination, the credential's real scopes. Uses the vendor's sandbox where one exists, otherwise a read-only production credential with a small page limit. Same container, with network allowed only to the vendor's API host. Results are compared with the mock run. | Customer supplies the credential | **Not built.** Readiness shows "tested against a mock only" as a warning. This is the next thing to build. |
| 5 | **Approval** | A second person has seen exactly what will run: endpoints, data fields (likely personal data flagged), network destinations and credentials | A different person from the requester | Built |
| 6 | **Production, staged** | A first production run should be limited (page cap, dry run that stores nothing), compared with the sandbox run, then scheduled. Pause automatically on repeated errors, and roll back with one click. | Customer turns on the schedule | Rollback built; staged first run, scheduling and auto-pause **not built** |

**Why every step is needed:**
- **The mock (3) can't catch documentation that is wrong.** It is built from the
  documentation, so it can only prove the code matches the docs.
- **The live check (4) can't run safely before the mock (3) passes.** Real credentials
  should never meet code that hasn't been checked.
- **Approval (5) is how a non-developer customer controls the change.** They read a plain
  permission summary, not code.

**Rules for the credentials customers give us:**
- **Least privilege:** read-only, with the narrowest scopes the vendor offers. The plan
  shows the scopes when the docs list them, and says so when they don't (Calendly's
  don't).
- **Never in generated code or in a release:** credentials are supplied at run time and
  stored encrypted.
- **Separate credentials for each stage.** A sandbox credential never becomes the
  production one.

## Requirement checklist

How each security requirement in the brief is met, where the code lives, and what is
not covered yet. "Tested" means an automated test in `backend/tests/` exercises it.

| Requirement | How | Where | Tested |
|---|---|---|---|
| URL validation and SSRF protection | Only http/https URLs pass, and credentials in URLs are refused. Blocked: private, loopback, link-local, multicast and reserved IPs (IPv4, IPv6, IPv4-mapped, and odd forms like `0x7f.1` or `2130706433`), plus internal hostnames such as `localhost` and `metadata.google.internal`. Addresses are checked again **when connecting** (DNS-rebinding safe) and on every redirect. Size, time and redirect limits apply. | `docs/safe_fetch.py` | Yes, including a real local server that is reachable but still refused |
| Private and internal network access | Same checks as above; YAML with aliases or Python tags is rejected (blocks memory bombs and code execution through YAML) | `docs/safe_fetch.py`, `docs/spec_loader.py` | Yes |
| Secure credential management | No secret has a default value; secrets are `SecretStr` and never printed. Encryption for stored credentials (Fernet, `CREDENTIAL_ENCRYPTION_KEY`) is implemented and tested, but no feature stores credentials yet. Generated code reads credentials from environment variables only. | `config.py`, `security/crypto.py`, codegen templates | Yes |
| No hardcoded API keys | A secret scan of generated code, docs and `.env.example` (private keys, AWS, GitHub, Slack, `sk-` keys, Google keys, JWTs, bearer tokens, secret-looking assignments). Any hit stops the pipeline. | `validation/secrets_scan.py` | Yes |
| No secrets in logs | Redaction by field name (`api_key`, `x-api-key`, `accessToken`, `client_secret`, `password`, `sessionid`…) and by value pattern, applied to the audit log, stored errors, AI evidence and sandbox logs. The sandbox also checks that the credential never appears in output. | `security/redaction.py`, `sandbox/verify.py` | Yes (catches secrets; leaves values like `passed` and `author` alone) |
| Static analysis of generated code | Six checks: syntax, policy rules `POL001`–`POL010`, secret scan, template integrity, ruff lint with security rules, ruff format | `validation/` | Yes; each rule has a planted-problem test |
| Isolated Docker execution | `--read-only`, `--cap-drop ALL`, `no-new-privileges`, non-root UID 10001, 512 MB memory with no extra swap, 1 CPU, 128 processes, a 64 MB `noexec` tmpfs, time limits; containers are cleaned up | `sandbox/docker_runner.py` | Yes, in real Docker 29.10.1: the reference package passes, the container cannot reach the internet or host and cannot write outside its tmpfs, and runaway code is killed |
| Network restrictions in the sandbox | Code runs on an `--internal` Docker network that can reach only the mock API container: no internet, no host. The credential is a random fake value. | `sandbox/docker_runner.py`, `sandbox/mock_server.py` | Yes, in real Docker (same tests) |
| API rate limiting | Per-client sliding windows: analysis 10/min, AI planning and generation 5/min, validation 10/min, sandbox tests 5/min, deployment actions 20/min, AI connectivity test 5/min. Each returns 429 with `Retry-After`. The generated client honours 429 and `Retry-After` too. | `security/rate_limit.py`, `api/*` | Yes |
| Read-only by default | Read-only is locked on in the configuration; plans may use only GET endpoints; policy rule `POL009` rejects non-GET calls; the sandbox checks that only GETs were made | `planning/`, `validation/policy.py`, `sandbox/verify.py` | Yes |
| No silent AI assumptions | Every plan item is marked `documented` or `inferred`; inferences must name an assumption; every assumption must be accepted by a person; unsupported categories are reported, not filled in; endpoints, params and fields are checked against the spec | `planning/` | Yes |
| Human approval before deployment | Plan approval before code generation. Deployment needs a request plus an approval **by a different person** who confirms the permission summary; the approval re-checks file hashes. | `pipeline/deployment.py` | Yes |
| Never run generated code on the server | The backend stores generated files and never imports or executes them; they run only in the sandbox. Deployment publishes files and does not execute them. | `sandbox/`, `deployment/registry.py` | By code review: the backend's only process calls are ruff (which reads code without running it) and the Docker CLI; `importlib` is used only to load templates |
| Mock responses for testing | The mock API is generated from the documented response schemas; test results say `mode=mock` | `sandbox/mock_server.py` | Yes |
| Audit logs | Every state change (create, analyze, config, plan, approvals, generation, validation, tests, corrections, deployment, rollback) is recorded with the actor and IP, secrets removed. The database refuses updates and deletes. | `security/audit.py` | Yes |
| Rollback | Restores an earlier immutable release after checking its hashes again; a release edited on disk is refused | `deployment/registry.py`, `pipeline/deployment.py` | Yes |

## Known gaps
- **No real authentication.** The person acting comes from the `X-Actor` header, so the
  two-person rule can be bypassed by anyone who can call the API. A real deployment needs
  a login (OIDC/SSO) and roles.
- **Rate limits and stage workers live in one process.** Several API instances would need
  a shared store (for example Redis) and a job queue.
- **The release registry is a local folder.** Production would use signed artifacts in
  an artifact store.
- **No live check against the real vendor API.** Readiness shows this as a non-blocking
  note. A run with a read-only vendor credential is not implemented yet.
- **Personal-data flags are a heuristic** based on field names, and the permission
  summary says so.
- **Prose-only documentation** (no OpenAPI spec) is recorded as a blocking gap; extracting
  endpoints from prose is not implemented.
