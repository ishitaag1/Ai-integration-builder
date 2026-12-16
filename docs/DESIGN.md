# Design: AI Integration Studio

This is the design deliverable for the PM brief ("generate the figma on how this will
look"). **It is not a Figma file.** Each screen below is a screenshot of the working
prototype, taken from a real run: the live Calendly docs, a plan and data modules
written by `gpt-6-luna`, real Docker sandbox tests, and a two-person approval. Nothing
on these screens is a mock-up.

To move this into Figma, import the PNGs in [`design/`](design/) as frames (one per
screen, 1440 px wide), or point an HTML-to-Figma import plugin at the running app
(`http://localhost:3000`) to get editable layers.

## Who it is for, and the design rule that follows

The brief says "we are asking customers to be developers". The design's answer is that
they shouldn't have to be. **The customer reviews decisions, never code.** Every screen
answers one question in plain language, and code is there to inspect, not to edit:

| Screen | The question it answers |
|---|---|
| API Explorer | What did the documentation actually say, and where is it silent? |
| Configuration | What will be fetched, which endpoints, and what did the AI have to assume? |
| Code Generation | What was produced, and which parts were written by AI? |
| Testing | Does it work, and how do we know? |
| Deployment | Is it safe to go live, what can it access, and who approved it? |

Three patterns carry this through every screen:
- **Documented vs inferred.** Anything the AI took from the docs is marked
  *Documented* (green); anything it inferred is marked *Inferred*, with the assumption
  that covers it (amber, for example "Inferred · A2"). Assumptions are never hidden in
  a tooltip.
- **Gaps are shown, not filled.** Where the docs are silent, the screen says so: "no
  usage metric is documented", "OAuth scopes not listed".
- **Status comes from stored evidence.** Every pass or fail links to the run that
  produced it: versions, timestamps, check counts, logs. No screen shows a success
  that wasn't recorded.

## Layout

- **Sidebar:** navigation (Dashboard, New integration) and a live **System** panel
  showing whether the backend, the AI provider and the Docker sandbox are ready. This
  sets expectations before a user starts a run that would fail.
- **Header:** the acting identity. The demo uses a switcher (Alice, integration engineer;
  Bob, approver) so the two-person approval can be shown; production would use SSO.
- **Integration step bar:** the five stages, each with a check, a spinner or a failure
  mark. A failed integration stays on the stage that failed. Any completed stage can
  be revisited.

## Screens

### 1. Dashboard
![Dashboard](design/01-dashboard.png)

Totals for all, successful, failed and in-progress integrations; the integrations
table with status badges; and recent activity read from the audit log. The two failed
rows are real: runs from before AI credentials were set up.

### 2. New integration
![New integration](design/02-new-integration.png)

Name, application and documentation URL, with a one-click Calendly example. The right
panel says what happens next, including that private and internal addresses are
blocked, so the safety checks are visible before the user submits anything.

### 3. API Explorer
![API Explorer](design/03-api-explorer.png)

What the docs say, with no AI involved yet: endpoint counts (read-only vs write,
paginated), each authentication scheme and how many endpoints use it, base URLs and
spec sources, documented rate limits, and **documentation gaps** with severity. Below,
resources and endpoints can be filtered; opening an endpoint shows its parameters,
response fields and pagination.

### 4. Configuration and plan review
![Configuration and plan review](design/04-configuration-plan-review.png)

The user picks the data (Users, Usage, or a custom category) and an auth scheme.
Language is fixed to Python and access is locked to read-only. The AI then proposes a
plan, which is **the main review point in the product**:

- each category's steps, endpoints, parameters and output fields, each marked
  *Documented* or *Inferred*;
- the **assumptions** (here A1 "users = members of the current organization" and A2
  "scheduled events are an acceptable usage proxy"), each with its reason and the risk
  if it's wrong. Every one must be ticked before code can be generated;
- documentation gaps and warnings.

The user can approve, reject with feedback, or ask the AI to plan again.

### 5. Code generation
![Code generation](design/05-code-generation.png)

The generated package as a file tree. AI-written files carry a robot badge and an
"AI-written" label; the others come from reviewed templates (here 4 AI-written, 20 from
templates). The preview shows each file's purpose, the endpoints it calls, its size and
its hash, with syntax highlighting. The code is read-only here on purpose.

### 6. Testing
![Testing](design/06-testing.png)

Five summary tiles (static validation, sandbox execution, API connectivity, pagination,
error handling), then the detail:
- **Static validation:** the six checks, each with error and warning counts. A finding
  shows the file, line and rule.
- **Sandbox tests:** the six Docker jobs (unit tests, connectivity per category, 429,
  401 and 500 scenarios), each expandable to its checks and logs. The header states
  the mode ("mock API") and the Docker version, so it's clear what was and wasn't
  tested.

When a check fails, this screen offers **Correct with AI** and shows each correction as a new
code version with its diff.

### 7. Deployment
![Deployment](design/07-deployment.png)

- **Integration readiness:** every blocking check, worked out from stored results for
  this exact code version, plus non-blocking warnings (here, "tested against a mock
  only" and the documentation gaps).
- **Customer approval:** one person requests, a different person approves after
  ticking that they reviewed the permission summary. The requester cannot approve.
- **Permission summary:** what the integration can do once live, in non-developer
  terms: access (read-only), network destinations, authentication, credential
  names, endpoints called, and data collected, with likely personal data flagged.
- **Deployment history:** requests, approvals, releases and rollbacks, with **Roll
  back** on the live release.

## States not shown here

These were checked in the running app during development but aren't captured above:
- the live progress view while analysis, planning, generation or tests run;
- a failed validation (findings with file and line) and a failed sandbox job with
  **Correct with AI**;
- the "Docker isn't running" and "AI provider not configured" messages;
- the plan rejection dialog, and the approval form as seen by the approver (Bob);
- the endpoint detail dialog in the API Explorer;
- loading skeletons and toasts.

A Figma version would add a frame for each.

## Visual language

- **Components:** shadcn/ui (Radix) on Tailwind CSS v4, with Lucide icons.
- **Type:** Geist for text, Geist Mono for paths, endpoint ids, field names and code.
- **Colour:** neutral greys with one blue accent (`oklch(0.488 0.217 264)`) for primary
  actions. Status colours carry meaning only: green for passed, documented and live;
  amber for inferred, warnings and assumptions; red for failed and blocking. A dark
  theme is defined but not yet used.
- **Shape:** cards with a 10 px radius, thin borders, little shadow. Badges for status;
  small method tags (GET in green, write methods in amber) for endpoints.

## Regenerating the screenshots

With the backend and frontend running, run headless Edge (or Chrome) once per screen
with a 1440 px window. Use a production build (`npm run build && npm run start`), so
Next's development badge isn't captured.
