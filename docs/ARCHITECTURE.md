# Architecture

AI Integration Studio turns an API documentation URL into a Python integration package
that people review, a sandbox tests, and a second person approves before release.
Calendly is the reference example.

## Components

```
 Browser (Next.js 16, React 19, Tailwind 4, shadcn/ui)        frontend/
   │  typed client generated from the backend OpenAPI schema (openapi-fetch)
   ▼
 FastAPI backend                                              backend/app/
   ├─ api/          HTTP routes, rate limits, the X-Actor identity
   ├─ pipeline/     one runner per stage; each stage is a PipelineRun with stored
   │                input, output, timing and errors
   ├─ docs/         Stage 1–2: SSRF-safe fetch, discovery, OpenAPI parsing
   ├─ ai/           provider-neutral layer: Anthropic (Claude) and OpenAI (GPT)
   ├─ planning/     Stage 3: plan schema and grounding checks against the spec
   ├─ codegen/      Stage 4 templates + AI module checks; Stage 7 corrections
   ├─ validation/   Stage 5: syntax, policy rules, secret scan, integrity, ruff
   ├─ sandbox/      Stage 6: Docker runner, mock API built from the spec, verifier
   ├─ deployment/   readiness, permission summary, release registry
   └─ security/     redaction, audit log, credential encryption, rate limiting
   │
   ├─ PostgreSQL (SQLite works for local runs)   integrations, runs, stages, specs,
   │                                             plans, artifacts, results, audit log
   └─ Docker (sandbox only)                      generated code never runs anywhere else
```

## The seven stages

Every stage reads stored JSON from the previous stage and writes validated JSON. Nothing
passes between stages as free text.

| # | Stage | AI? | Input → output | Where |
|---|---|---|---|---|
| 1 | Documentation extraction | No | URL → `DocBundle` (fetched specs and pages, with hashes) | `docs/discovery.py`, `docs/safe_fetch.py` |
| 2 | API understanding | No | `DocBundle` → `ApiSpec` (endpoints, auth, params, schemas, pagination, rate limits, gaps; each item has its source) | `docs/openapi_parser.py` |
| 3 | Integration planning | Yes | `ApiSpec` + config → `IntegrationPlan` | `planning/`, `pipeline/planning.py` |
| 4 | Code generation | Partly | approved plan → files | `codegen/`, `pipeline/generation.py` |
| 5 | Static validation | No | files → `ValidationReport` | `validation/`, `pipeline/validation.py` |
| 6 | Sandbox testing | No | validated files → `TestReport` | `sandbox/`, `pipeline/testing.py` |
| 7 | Error analysis and correction | Yes | failed checks → new code version + diff | `codegen/correction.py`, `pipeline/correction.py` |

Stages 1–2 use no AI, so the specification is exactly what the documentation says. The
AI works only from that specification.

### Stage 3: planning
The AI maps each requested data category to documented endpoints. The output is checked
against the specification before anyone sees it:

- every endpoint, parameter and response field must exist in the spec;
- only GET endpoints are allowed;
- each value is marked `documented` or `inferred`, and every inference must point to a
  named assumption;
- a category the API cannot serve is marked unsupported, never filled in.

An invalid plan gets one repair attempt, then the run fails. A person must accept every
assumption and approve the plan before any code is generated.

### Stage 4: code generation
- **From templates:** the infrastructure files (API client, auth, pagination, errors,
  logging, config, CLI, test fixtures, packaging). They are rendered from the approved
  plan.
- **Written by AI:** one data module per category (for example `users.py`, `usage.py`)
  and its tests. Before acceptance the code may use only allowed imports and the plan's
  endpoints, must produce every planned field, and may not contain raw URLs or
  `eval`/`exec`/`open`.

Each file stores its origin (template or AI), its hash and the endpoints it uses.

### Stage 5: static validation
The code is never run at this stage. Six checks:

- syntax
- policy rules (`POL001`–`POL010`): imports, file and process access, URLs, read-only
  endpoints, file layout
- secret scan
- template integrity: template files must match what the approved plan renders
- ruff lint, including security rules
- ruff format

Any error stops the pipeline.

### Stage 6: sandbox testing
The generated package runs in Docker against a mock API built from the spec's documented
response schemas. The six jobs are:

- the generated unit tests;
- one connectivity run per category, which checks that:
  - only planned endpoints were called, only GETs were made, and only documented
    parameters were sent;
  - authentication was sent on every request;
  - every page was fetched;
  - output fields and values match the mock data;
  - the credential never appears in the output;
- three error scenarios: HTTP 429 with `Retry-After`, 401 and 500.

### Stage 7: correction
Only AI-written files named in the failures can change. A correction:

- receives the failure evidence (secrets removed);
- must follow the approved plan and keep every test;
- becomes a new code version with a stored diff, followed by validation and sandbox
  tests again;
- is limited to 3 per generation.

Failures in template files are reported, never "fixed" by AI.

## Deployment
- **Readiness** is worked out from stored results for the exact code version each time
  it is asked for. There is no "ready" flag that could go stale.
- **Approval:** a deployment request must be approved by a different person, who confirms
  they reviewed the permission summary (endpoints, data fields, network destinations,
  credentials).
- **Release:** approval publishes an immutable bundle with SHA-256 hashes to a release
  registry (a local folder in this prototype) and moves the `ACTIVE` pointer.
- **Rollback:** restores an earlier release after checking its hashes again.
- **Nothing is executed on deployment.**

## Data model (main tables)
- `integrations`: status machine, from `draft` to `deployed`, or `failed` at any step.
- `pipeline_runs` and `pipeline_stages`: kind, status, input/output JSON, errors, timing,
  and the AI provider and model used.
- `api_specs`: versioned `ApiSpec` JSON.
- `integration_configs`: data categories, auth scheme, language, read-only.
- `integration_plans`: versioned plans, with the reviewer, the accepted assumptions and
  the review note.
- `generated_artifacts`: every file of every code version, with origin, hash and
  endpoints used.
- `validation_results` and `test_runs`: per run and code version.
- `deployments`: request, approval, release path, active flag, rollback links.
- `audit_logs`: append-only (the database refuses updates and deletes), secrets removed.

## Request flow and concurrency
- **Long-running stages** run as background tasks. The request "claims" the integration
  by moving it to a busy status, so only one stage runs at a time per integration. The UI
  polls the status.
- **Prototype limitations:**
  - stages run inside the API process, and a run that dies is recovered after a timeout;
  - rate limits are kept in memory per process;
  - identity comes from the `X-Actor` header, with no login.
