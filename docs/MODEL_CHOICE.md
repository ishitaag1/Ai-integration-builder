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

## First live run (GPT only, 2026-12-16)

One Calendly run with `gpt-6-luna` (Claude was not configured), users and usage:

| Stage | Result |
|---|---|
| Planning | Plan v1 accepted after **one repair**: the first answer reused a step id and a config key, which the grounding checks rejected. 2 calls, 46.2k input / 4.7k output tokens, 40 s. The plan marked usage as an inferred proxy (scheduled events), recorded "no usage metric documented" as a gap, and raised 2 assumptions. |
| Code generation | Both modules accepted after **one repair each**: the first answers imported the package in tests in a form Stage 4 rejected but Stage 5 allows. 4 calls, 38.4k input / 6.6k output tokens, 49 s. |
| Static validation | Passed, 0 errors, 0 warnings |
| Sandbox (real Docker) | All 6 jobs passed on the first run: 25 unit tests (+1 template test skipped as not applicable), both categories, 429/401/500. No AI correction needed. |

The import repair came from Stage 4 being stricter than Stage 5 and from a prompt that
did not say which import form to use. Both are fixed: Stage 4 now applies Stage 5's rules,
and the prompt names the forms. One run is an anecdote, not a benchmark.

## Comparing Claude and GPT
There is no Claude run yet, so **no comparison**. To produce one:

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
