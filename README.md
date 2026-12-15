# AI Integration Studio

Turns an API documentation URL into a reviewed, tested, approved integration codebase.
Calendly is the reference example.

## Status

| Step | Module | State |
|---|---|---|
| 1 | Backend foundation, DB models, audit log, redaction, SSRF-safe fetcher | Done |
| 2 | Doc ingestion and spec parsing (Stages 1–2) | Done (OpenAPI path; prose-only docs need step 3) |
| 3 | AI provider layer (Claude / GPT) | Done (live call needs credentials) |
| 4 | Planning and code generation (Stages 3–4) | Not started |
| 5 | Static validation (Stage 5) | Not started |
| 6 | Docker sandbox and fix loop (Stages 6–7) | Not started |
| 7 | Approval, deployment, rollback | Not started |
| 8 | Frontend | Not started |

## Backend setup

```powershell
cd backend
python -m venv .venv
.\.venv\Scripts\python -m pip install -e ".[dev]"
Copy-Item .env.example .env   # then edit DATABASE_URL and CREDENTIAL_ENCRYPTION_KEY
.\.venv\Scripts\alembic upgrade head
.\.venv\Scripts\uvicorn app.main:app --reload
```

## Tests

```powershell
.\.venv\Scripts\python -m pytest            # unit + API tests (SQLite, no network)
.\.venv\Scripts\python -m pytest -m network # live Calendly fetch + one small billable call per configured AI provider
$env:TEST_DATABASE_URL = "postgresql+psycopg://..."; .\.venv\Scripts\python -m pytest -m postgres
.\.venv\Scripts\ruff check .
```
