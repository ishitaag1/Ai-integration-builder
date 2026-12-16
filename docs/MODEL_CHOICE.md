# Model choice

The AI is used in two stages only: **planning** (Stage 3) and **writing data modules and
corrections** (Stages 4 and 7). Everything else (fetching docs, parsing the spec,
validation, sandbox checks, readiness) is deterministic code, so model quality affects
how good the plan and modules are, but cannot bypass a check.

## Providers

Both providers sit behind one interface (`app/ai/base.py`) and return JSON that is
checked against the same Pydantic schemas (`app/ai/service.py`). Output that fails the
schema gets a bounded repair attempt (`AI_MAX_VALIDATION_RETRIES`, default 1); after that
the stage fails with the validation errors recorded.

| | Claude (default) | GPT (for comparison) |
|---|---|---|
| Setting | `AI_PROVIDER=anthropic`, `ANTHROPIC_MODEL` (default `claude-opus-5-5`) | `AI_PROVIDER=openai`, `OPENAI_MODEL` (no default: name the model you compare) |
| Credentials | `ANTHROPIC_API_KEY`, or `ant auth login` | `OPENAI_API_KEY` |
| Structured output | `output_config.format` with a JSON schema | Responses API `text.format`, strict JSON schema |
| Reasoning | adaptive thinking (always on for this model); depth via `ANTHROPIC_EFFORT`, default `high` | model default |
| Refusals | server-side fallback (beta) on by default; the model that actually answered is recorded. Turn off with `ANTHROPIC_FALLBACKS_ENABLED=false`. | reported as a refusal error |

Every AI call records the provider, the requested and actual model, input and output
tokens, cached tokens, latency and the request id. They appear on each run's stages
(`GET /api/integrations/{id}/runs`) and in the UI.

## Why Claude Opus 5.5 is the default
- **The work is long-context reasoning.** The planner reads a summary of a large spec
  (Calendly has 90 endpoints) and has to map vague requests ("usage") to the right
  documented endpoints. It must also say clearly when something is inferred.
- **Structured outputs and adaptive thinking** fit a pipeline built on schema-checked
  JSON.
- **The grounding checks catch mistakes either way.** A cheaper model can be tried by
  setting `ANTHROPIC_MODEL`: the checks stay the same, so a weaker plan fails checks
  instead of reaching code.

## Comparing Claude and GPT
No live model run has happened in this environment yet (no credentials were
configured), so **there are no comparison results here**. To produce them:

1. Set both providers' credentials in `backend/.env` and restart the backend.
2. Run the same integration once per provider. Choose the provider in the UI (the
   provider picker on the Configuration, Code and Testing screens) or with the script:
   ```powershell
   cd backend
   .\.venv\Scripts\python scripts/e2e_calendly.py --provider anthropic
   .\.venv\Scripts\python scripts/e2e_calendly.py --provider openai
   ```
3. Compare per run:
   - whether the plan passed grounding checks first time or needed a repair;
   - how many items are `inferred` vs `documented`, and how many assumptions there are;
   - validation errors in AI-written modules;
   - sandbox checks failed, and corrections needed to pass;
   - tokens, latency and cost, from the run stages.

One run per provider is an anecdote. Use several runs, and other APIs besides Calendly,
before drawing conclusions.
