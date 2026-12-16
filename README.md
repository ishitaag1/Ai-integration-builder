# AI Integration Studio

Turns an API documentation URL into a reviewed, tested, approved integration codebase.
Calendly is the reference example.

Docs: [Architecture](docs/ARCHITECTURE.md) · [Safeguards](docs/SAFEGUARDS.md) ·
[Model choice](docs/MODEL_CHOICE.md) · [Design (screens)](docs/DESIGN.md)

## Status

| Step | Module | State |
|---|---|---|
| 1 | Backend foundation, DB models, audit log, redaction, SSRF-safe fetcher | Done |
| 2 | Doc ingestion and spec parsing (Stages 1–2) | Done (OpenAPI path; prose-only docs need step 3) |
| 3 | AI provider layer (Claude / GPT) | Done (live call needs credentials) |
| 4 | Planning and code generation (Stages 3–4) | Done (tested with scripted AI output; live run needs credentials) |
| 5 | Static validation (Stage 5) | Done |
| 6 | Docker sandbox and fix loop (Stages 6–7) | Done (real Docker tests pass) |
| 7 | Approval, deployment, rollback | Done (publishes to a local release registry) |
| 8 | Frontend (Next.js dashboard, all seven screens) | Done (checked in the browser; AI and Docker screens need credentials and Docker for live runs) |
| 9 | End-to-end run and docs | Done up to the credential and Docker limits (see below) |

## What you need to configure

| For | Set | Without it |
|---|---|---|
| Planning, code generation, corrections | `ant auth login`, or `ANTHROPIC_API_KEY` in `backend/.env` (optionally `OPENAI_API_KEY` and `OPENAI_MODEL` to compare) | Planning fails and the screen says what to set |
| Sandbox tests | Docker Desktop running | Sandbox tests are refused, with the reason shown |
| PostgreSQL | `DATABASE_URL` in `backend/.env` | Use SQLite for local runs (below) |
| Encrypting stored credentials | `CREDENTIAL_ENCRYPTION_KEY` in `backend/.env` | Nothing yet: no feature stores credentials (the sandbox uses fake values), but encryption refuses to run without a key |

Restart the backend after changing `backend/.env`.

## Demo walkthrough

1. Start the backend and frontend (below) and open http://localhost:3000.
2. **Create integration**, then **Use the Calendly example**. Stages 1–2 fetch the live
   Calendly docs (about 10 s): the API Explorer shows 90 endpoints, auth schemes, rate
   limits and documentation gaps. Click an endpoint to see its parameters and fields.
3. **Configuration:** keep *Users* and *Usage*, save, then **Generate plan**. Review
   which endpoints each category uses, what is documented and what is inferred, then tick
   every assumption and approve (or reject with feedback).
4. **Code generation:** **Generate code**. Browse the files: AI-written modules are
   marked; the rest come from templates. Static validation runs automatically.
5. **Testing:** **Run sandbox tests**: unit tests, one run per category against the mock
   API, and 429/401/500 scenarios. If something fails, read the error report and
   optionally **Correct with AI** (diff shown, re-tested).
6. **Deployment:** as Alice, **Request deployment**. Switch the identity (top right) to
   Bob, review the permission summary, tick the acknowledgement, and **Approve and
   deploy**. Roll back from the same screen.

Or run the same flow from a terminal, against the running backend. It stops at plan
review (asks you to type `yes`) and after requesting deployment (a second person approves
in the UI). Rerun with `--integration ID` to resume:

```powershell
cd backend
.\.venv\Scripts\python scripts/e2e_calendly.py
```

Exit code 0 means finished or waiting for a person, 1 means a stage failed, and 2 means
blocked by missing configuration.

## Backend setup

```powershell
cd backend
python -m venv .venv
.\.venv\Scripts\python -m pip install -e ".[dev]"
Copy-Item .env.example .env   # then edit DATABASE_URL and CREDENTIAL_ENCRYPTION_KEY
.\.venv\Scripts\alembic upgrade head
.\.venv\Scripts\uvicorn app.main:app --reload
```

For a quick local run without PostgreSQL, SQLite works:

```powershell
cd backend
$env:DATABASE_URL = "sqlite:///./var/dev.db"; .\.venv\Scripts\alembic upgrade head
$env:DATABASE_URL = "sqlite:///./var/dev.db"; .\.venv\Scripts\uvicorn app.main:app --port 8000
```

## Frontend

Next.js 16, TypeScript, Tailwind 4 and shadcn/ui. It talks to the backend at
`NEXT_PUBLIC_API_URL` (default `http://localhost:8000`).

```powershell
cd frontend
npm install
npm run dev        # http://localhost:3000
```

- `npm run gen:api` regenerates `lib/api-schema.d.ts` from the backend's OpenAPI schema,
  so a backend change that breaks the frontend fails `npm run typecheck`.
- `npm run lint`, `npm run typecheck` and `npm run build` must pass.
- The identity switch (top right) sets the `X-Actor` header. It exists to demo two-person
  approval (Alice requests, Bob approves); it is not authentication.
- Every number, status and check on screen comes from the backend. Nothing is simulated in
  the browser: without AI credentials, planning fails and says what to configure; without
  Docker, sandbox tests are refused and the reason is shown.

## Pipeline API (steps 2–7)

| Call | What it does |
|---|---|
| `POST /api/integrations/{id}/analyze` | Stages 1–2: fetch the docs, build the structured API spec |
| `PUT /api/integrations/{id}/config` | Choose data categories (e.g. `users`, `usage`) and, optionally, a documented auth scheme. Read-only, Python only |
| `POST /api/integrations/{id}/plan` | Stage 3: AI maps each category to documented endpoints. Every step is checked against the spec; anything not documented must be marked inferred with an assumption |
| `POST /api/integrations/{id}/plans/{v}/approve` | A person accepts the plan; every assumption must be accepted by id |
| `POST /api/integrations/{id}/plans/{v}/reject` | Reject with feedback; re-plan with that feedback |
| `POST /api/integrations/{id}/generate` | Stage 4: renders the fixed infrastructure files from templates and has AI write one data module plus tests per category, checked before acceptance |
| `GET /api/integrations/{id}/artifacts` and `/artifacts/file?path=` | Generated files with origin (`template` or `ai`), hash and endpoints used |
| `POST /api/integrations/{id}/validate` | Stage 5 (also runs automatically after generation): syntax, product policy, secret scan, template integrity, ruff lint and format. Static only; the code is never run |
| `GET /api/integrations/{id}/validation` | Latest report: each check with its findings (rule, file, line, severity). Any error blocks sandbox testing |
| `GET /api/sandbox/status` | Whether Docker is available for sandbox tests |
| `POST /api/integrations/{id}/test` | Stage 6: runs the exact code version that passed validation in Docker against a mock API built from the spec. Jobs: generated unit tests (no network), one live-like run per category, and error scenarios (429, 401, 500) |
| `GET /api/integrations/{id}/test-results` | Every job with its checks (endpoints called, read-only, auth, documented params, pagination, output fields and values, no secret in output) and redacted logs |
| `POST /api/integrations/{id}/fix` | Stage 7, started by a person: AI corrects only the AI-written module and tests named in the failures, as a new code version with a diff; then validation and sandbox tests run again. At most 3 corrections per generation; may not reduce the number of tests |
| `GET /api/integrations/{id}/corrections` | Each correction: evidence sent, files changed, diffs, AI notes |
| `GET /api/integrations/{id}/deployment/readiness` | Blocking checks (approved plan, accepted assumptions, validation and sandbox passed for this exact code version, file hashes intact, read-only), warnings (mock-only testing, documentation gaps) and the permission summary (endpoints, auth, scopes, data fields, likely personal data) |
| `POST /api/integrations/{id}/deployments` | Request a deployment of the current code version (only when ready) |
| `POST /api/integrations/{id}/deployments/{dep}/approve` | A different person approves after acknowledging the permissions. Readiness and file hashes are checked again, then the release is published |
| `POST /api/integrations/{id}/deployments/{dep}/reject` | Reject a request, with a reason |
| `POST /api/integrations/{id}/deployments/rollback` | Restore the previous release (or a chosen one) after re-checking its hashes |
| `GET /api/integrations/{id}/deployments` | Deployment history with who requested, approved, deployed and rolled back |

**Deployment target (prototype).** "Production" is a local release registry (`RELEASE_DIR`,
default `backend/var/releases`): each approved release is an immutable folder of the exact
tested files plus `release.json` with their SHA-256 hashes, and `ACTIVE` names the live one.
The backend never runs released code, and no credentials are stored in a release; whoever
runs it supplies them through environment variables.

Generated code is never executed by the backend process. It runs only in throwaway Docker
containers: read-only root and code mount, no capabilities, non-root user (uid 10001),
no-new-privileges, 512 MB / 1 CPU / 128 processes, and either no network or an internal
network that reaches only the mock API (no internet, no host). Credentials in the sandbox
are random fake values; real credentials are never used in testing.

## Tests

```powershell
.\.venv\Scripts\python -m pytest            # unit + API tests (SQLite, no network)
.\.venv\Scripts\python -m pytest -m docker  # real sandbox runs (Docker Desktop must be running)
.\.venv\Scripts\python -m pytest -m network # live Calendly fetch + one small billable call per configured AI provider
$env:TEST_DATABASE_URL = "postgresql+psycopg://..."; .\.venv\Scripts\python -m pytest -m postgres
.\.venv\Scripts\ruff check .
```
