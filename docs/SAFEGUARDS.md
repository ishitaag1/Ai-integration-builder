# Safeguards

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
| Isolated Docker execution | `--read-only`, `--cap-drop ALL`, `no-new-privileges`, non-root UID 10001, 512 MB memory with no extra swap, 1 CPU, 128 processes, a 64 MB `noexec` tmpfs, time limits; containers are cleaned up | `sandbox/docker_runner.py` | Flag tests pass; **the real Docker tests have not run here** (Docker Desktop not running) |
| Network restrictions in the sandbox | Code runs on an `--internal` Docker network that can reach only the mock API container: no internet, no host. The credential is a random fake value. | `sandbox/docker_runner.py`, `sandbox/mock_server.py` | Same as above |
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
- **Docker isolation has not run on this machine.** The hardening flags are unit-tested;
  the container tests are skipped until Docker Desktop runs (`pytest -m docker`).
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
