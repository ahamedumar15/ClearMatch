# ClearMatch: Designation Response Agent

When a new sanctions designation arrives, ClearMatch updates the watchlist, re-screens every
customer, clears false matches and puts true matches in front of a Compliance Officer, with an
audit trail for every decision. Code Crunch 2026, Risk & Compliance track.

All data is synthetic. No real person, ID or notice is used.

## Quick start

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements-dev.txt   # app + pytest
python scripts/make_data.py                     # 500 customers, answer key, 2 FIU notices (already in data/)
copy .env.example .env                          # then set CLAUDE_CODE_OAUTH_TOKEN (or ANTHROPIC_API_KEY)
streamlit run app.py                            # dashboard
python -m pytest                                # tests, no credentials or network needed
```

Command line, no dashboard:

```powershell
python -m clearmatch.run --notice data/notices/fiu_2026_014_volkanov.txt --backend agent_sdk
python -m clearmatch.run --notice data/notices/fiu_2026_015_unreadable.txt --backend mock   # escalates at intake
python -m clearmatch.eval --runs 2 --backend agent_sdk                                       # answer key, twice
python -m clearmatch.watch --backend agent_sdk                                               # inbox watcher
```

### Inbox watcher

`python -m clearmatch.watch` checks `runtime/incoming/` every 5 seconds and starts a run for each `.txt` notice
dropped there, oldest first, with no one pressing a button. A notice moves to `runtime/inbox/` once its run
starts, so it is never picked up twice. It waits in the folder while another run is live, while the kill switch is
on, and for 2 seconds after its last change (a file still being copied is not read half-written). The watcher and the
dashboard claim a run in one database statement, so they never start two at once. `--once` processes what is waiting
and exits. Set `CLEARMATCH_INCOMING_DIR` to watch another folder, such as a shared drive. Runs it starts show
*from the inbox* on the Runs page, and the sidebar shows whether a watcher is on. While it is on, an open Runs page
checks every 3 seconds and switches to a run the watcher starts; an officer looking at an older run gets a
notification instead.

Three backends run the same flow:

| Backend | Credential | How models are called |
| --- | --- | --- |
| `agent_sdk` | `CLAUDE_CODE_OAUTH_TOKEN` (from `claude setup-token`), or this machine's Claude Code login | Claude Agent SDK; our 4 triage tools served from an in-process MCP server |
| `api` | `ANTHROPIC_API_KEY` | Anthropic Messages API, manual tool loop |
| `mock` | none | Deterministic rule-based stand-in with synthetic token counts; the on-stage fallback, labelled MOCK |

The Agent SDK backend switches off Claude Code's built-in tools (`tools=[]`), skips user settings,
plugins and hooks (`setting_sources=[]`), loads only our MCP server (`--strict-mcp-config`,
`ENABLE_CLAUDEAI_MCP_SERVERS=false`) and denies anything not pre-approved (`permission_mode="dontAsk"`).
Without the MCP lock-down, Claude Code also loads the account's claude.ai connectors, which cost about
2,700 tokens on every call. Costs shown are API-equivalent, priced from token counts.

## How it works

| Stage | What happens | Model |
| --- | --- | --- |
| 1 Intake | Read the FIU notice, extract name, aliases, DOB, nationality, IDs; add to watchlist | Haiku 5.5, structured output |
| 2 Re-screen | Fuzzy-match all customers with a transliteration table; each hit is an alert | None (zero tokens) |
| 3 Triage | Per alert: `get_kyc`, `get_sanctions_entry`, compare, `write_decision`, `submit_for_approval` | Haiku 5.5 if DOB or ID clearly conflict, else Sonnet 5.5 |
| Human | Compliance Officer decides every freeze recommendation and escalation on the dashboard | None |

Guardrails: nothing the intake model read reaches the watchlist unless it can be found in the notice text; a CLEAR
without a DOB or ID conflict is overridden to ESCALATE in code; the agent can only read its own alert's customer and
entry; it can recommend a freeze but never freeze.

Safety limits: each agent stops at $0.02 or 6 turns, a designation at $0.50, and a kill switch (dashboard
button, or create the `KILL` file in the runtime folder) stops every agent. An agent that stops early never
leaves its alert open: the alert escalates to a human. Model usage is logged in the `cost_log` table for
operations; the officer's dashboard does not show it.

## Dashboard

`streamlit run app.py`, then pick a notice and press **Receive notice and run agent**. It refreshes every 2 seconds
while a run is live and stops once it finishes. Only one run can be live at a time, and none can start while the kill
switch is on. A run whose process died is failed on the next dashboard load, and its open alerts go to a human.

| Page | Shows |
| --- | --- |
| **Officer queue** (landing page) | Every alert waiting for an officer, across all runs: freeze recommendations first, then the longest waiting. Open a case to decide it. A second tab holds relationship findings from the graph |
| **Runs** | Each notice received: the 5-step pipeline live, a safety band (kill switch, agents stopped by a limit), name-hit cards, a live activity feed, the alerts table, any case, and the run's audit trail in plain language |
| **Graph Intelligence** | How the designated person connects to customers through relationship records, live during a run |
| **Watchlist** | Every designated person screened against, newest first |

A case shows the customer and the designated person side by side, one row per field (name, date of birth, ID
numbers, nationality) marked match, close, different or missing; the agent's reasoning and evidence; **what would
resolve this** (for example "Obtain the customer's passport or NIC number"), computed from which identifiers are
missing or only close; the officer's decision; and the case history. An approved freeze offers a **FIU report
draft** to download (plain text, marked DRAFT; set `CLEARMATCH_INSTITUTION` to fill in the reporting institution).

The sidebar holds the officer's name, the count of alerts awaiting an officer, the notice picker and start button,
the kill switch, and an Admin section (safety limits, tracing, demo reset).

### Notices that need a human before screening

- **Unreadable notice:** the run stops at intake as *Notice unreadable*. Its Runs page shows a form pre-filled with
  whatever the agent could read. A named officer types the rest from the original (a name, and a date of birth or
  ID number, are required) and the run continues to re-screening and triage. The entry is audited against them.
- **Details not found in the notice:** every name, alias, date of birth, ID number and reference the agent reads
  must appear in the notice text (dates in any common format). If one does not, nothing is added to the watchlist:
  the run stops as *Details to confirm*, and the same form names the fields to check. A misread date of birth or
  ID would otherwise show the designated person's own record as a conflict, and could clear them.
- **Notice already processed:** a designation reference already on the watchlist is not added or re-screened
  again. The run ends as *Already processed* and names the earlier run.

### Officer decisions

Every alert the agent cannot close goes to a named Compliance Officer. Decisions are refused without a name, and
refused if the alert changed since the page loaded (a stale page or a second officer cannot overwrite a decision).

| Alert status | Officer can | Note |
| --- | --- | --- |
| `PENDING_APPROVAL` (agent recommends a freeze) | Approve freeze, Reject recommendation | Required to reject |
| `ESCALATED` (agent could not decide) | Close as false positive, Freeze account, Request more information | Required |
| `INFO_REQUESTED` | Close as false positive, Freeze account | Required |

An approved freeze marks the customer's account `Frozen`. Every decision is written to the audit trail.

## Graph Intelligence

The **Graph Intelligence** page shows how a designated person connects to customers through companies, directors,
accounts and payments. It updates while a run is in progress. All relationship data is synthetic, and a path is a
lead for an officer to review, not evidence of wrongdoing, ownership, control or a sanctions breach.

### See the graph grow

```powershell
streamlit run app.py
```

1. In the sidebar, pick **Mock: no model calls** (no credentials or network needed).
2. Open **Graph Intelligence**.
3. Press **Receive notice and run agent** with `fiu_2026_014_volkanov.txt`. A run that is already processed ends as
   *Already processed*; use **Admin → Reset all demo data** first to run it again.

The page refreshes every second (`CLEARMATCH_GRAPH_POLL_S`) while the run is live. The canvas adds new nodes and
relationships in the order the run produced them, without reloading. The designation appears first, then registry
matches, name-screening hits, the relationship paths to four customers, the findings, and the agent's decisions. A
mock run finishes in about a second, so on the mock backend most of the growth is the staggered fade-in. A live
backend run takes about a minute. The run reaches the graph through the same steps whether it was started from the
sidebar, the inbox watcher or `python -m clearmatch.run`.

On the page:

- **Canvas:** pan, zoom and drag. Select an entity or relationship for its details, sources, change history and
  cases. **Expand** adds an entity's direct relationships, **Focus selection** hides everything more than two steps
  away, and **Fit** / **Reset layout** reframe the view. Once you pan or zoom, live updates stop moving the view.
- **View options:** search by name or ID, filter by entity and relationship type, and toggle evidence nodes,
  unverified links, transactions and animation. Reduced-motion settings are respected.
- **Tabs:** *Live timeline* (the run's events; select a row to show its entity), *Findings* (filter, sort and open
  one), *Path inspector* (the best-evidenced paths between any two entities, explained step by step), and *Data
  quality* (possible duplicates, conflicting ownership filings, stale records, relationships with no source).

The look: each entity type has its own icon, gradient and halo (designated person red, customers blue,
organisations violet, accounts teal, transactions amber, evidence grey). Each relationship is a curve that blends
from its source's colour into its target's. How a relationship is known is shown by the line pattern (solid
evidenced, dashed inferred, dotted unverified, red dashed disputed) and a mark on its label, never by colour alone.

### The synthetic scenario

[clearmatch/graph/demo.py](clearmatch/graph/demo.py) holds an invented corporate registry, accounts and payments
around existing synthetic customers, and loads with the database (again after a demo reset). Every record cites a
synthetic source:

| Customer | How the records link them | Finding |
| --- | --- | --- |
| C00407 | Registry person (DOB and passport agree with the designation) owns 70% of Northgate, which owns 80% of Bluewater, which the customer co-owns | Indirect ownership; indicative 70% × 80% = 56% |
| C00444 | Director of the same company as the registry person, on a 2022 filing | Common director; stale record, conflicting ownership filings |
| C00481 | Paid USD 48,000 into Northgate's account | Shared counterparty, 6 steps |
| C00148 | Declared a share in a company whose director is recorded only as "A. Volkanov" | Incomplete evidence: name-only match, unverified share |
| C00259 | Shares only an address with that company | None: a shared address alone links no one |
| C00185 | Director of an unconnected company | None |

### How it works

New dependency: `networkx>=3.4` (in `requirements.txt`); `pip install -r requirements.txt` picks it up.

| Module | Purpose |
| --- | --- |
| [clearmatch/graph/schema.py](clearmatch/graph/schema.py) | Typed nodes, edges and evidence, their validation, and the SQLite tables |
| [clearmatch/graph/store.py](clearmatch/graph/store.py) | Idempotent upserts with a change log, review status with version checks, ordered events with a cursor |
| [clearmatch/graph/demo.py](clearmatch/graph/demo.py) | The deterministic synthetic fixture |
| [clearmatch/graph/traversal.py](clearmatch/graph/traversal.py) | NetworkX: bounded neighbourhoods, components, evidence-ranked simple paths |
| [clearmatch/graph/analysis.py](clearmatch/graph/analysis.py) | Findings, ownership chains, signals, staleness, conflicts, duplicate candidates. No model calls |
| [clearmatch/graph/service.py](clearmatch/graph/service.py) | Hooks the pipeline and officer workflow call; the finding lifecycle |
| [clearmatch/graph/payload.py](clearmatch/graph/payload.py) | Bounded, KYC-free payloads for the browser |
| [clearmatch/ui/pages/graph.py](clearmatch/ui/pages/graph.py), [finding_view.py](clearmatch/ui/finding_view.py), [graph_canvas.py](clearmatch/ui/graph_canvas.py) | The page, a finding as a case, the canvas component |
| [clearmatch/ui/graph_component/](clearmatch/ui/graph_component) | The canvas: `graph.js` and Cytoscape.js 3.30.4, bundled locally (MIT, licence alongside). No CDN at runtime |

- **Storage:** six tables in the existing SQLite database (`graph_nodes`, `graph_edges`, `graph_evidence`,
  `graph_events`, `graph_findings`, `graph_changes`). They are created with `CREATE TABLE IF NOT EXISTS` on start, so an
  existing database gains them without losing anything. Stable IDs (`CUS-C00288`, `ORG-0001`, `DSP-<reference>`),
  unique keys and change-only upserts mean a retried run adds no duplicate nodes, edges, events or findings.
- **Live events:** the pipeline writes an event as each step happens. The steps are notice received, read and
  validated; designation recorded; screening started, then progress every 100 customers; each name hit;
  relationships, evidence and paths found; findings created and sent for review; agent and officer decisions; and the
  run's end, including runs that fail or are interrupted. Each event has a sequence number, so the page reads them in
  order and never twice.
- **Analysis:** after screening, a bounded search (`CLEARMATCH_GRAPH_MAX_DEPTH`, default 6 steps) starts from the
  designated person. It must first pass through a registry person matched with the screening engine's rules: matching
  DOB or ID gives an evidenced link, name only an unverified one, and clearly different identifiers no link. It never
  runs through name-screening hits, dismissed records or shared addresses. One finding per customer uses the
  best-evidenced path; other paths are counted but never added together. Ownership is multiplied along one documented
  chain only, and is not calculated when a percentage is missing or the filings disagree.
- **Provenance:** every relationship cites an evidence record: its source reference, an excerpt, a SHA-256 hash of the
  source text, its date and whether it is synthetic. The notice's evidence hashes the whole notice. Every change to a
  node, relationship, evidence record, review status or finding is kept in `graph_changes`.
- **Findings reach officers:** in the **Officer queue** (*Relationship findings* tab), in the sidebar count, and on the
  graph page. A named officer can confirm the relationship is supported, request more information, escalate for
  investigation or dismiss, always with a reason. Decisions are refused if the finding changed since the page loaded.
  Each is audited, and the canvas, timeline and findings update straight away.

Safety rules the code enforces (tests in [tests/test_graph.py](tests/test_graph.py)):

- **No freezing:** the graph cannot freeze an account; there is no such function. Only the existing alert approval can.
- **Alerts untouched:** a graph finding never changes a screening alert or its safeguards, and dismissing one leaves
  the customer's alerts as they were.
- **Failures are visible:** a graph failure is printed and audited as `graph_error` and shown on the timeline.
  Screening and triage carry on without it.
- **Kill switch:** it stops the relationship search. Findings already created stay open for an officer, and an
  interrupted run never marks anything resolved.
- **No KYC in the browser:** the browser gets IDs, short labels, types and statuses only. The entity panel shows a
  customer's account facts, not identity documents. LangSmith receives span names and run IDs only.

Limitations:

- The relationship records are a synthetic fixture. There is no connector to a real corporate registry or payment
  system.
- Live updates are polled every second, not pushed.
- The browser receives the run's bounded graph (at most 300 entities) on each refresh and applies only the
  difference. That is fine at demo scale and has not been measured at production scale.
- Findings are found once, right after screening. Records added later are not re-checked against old designations.
- Ownership figures are indicative. They are not legal ownership or control determinations, and they do not
  aggregate several paths.

## Observability: LangSmith

Set `LANGSMITH_API_KEY` in `.env` (with `LANGSMITH_TRACING=true`, project `clearmatch` by default).
Each designation becomes one trace:

```
designation_run
├── intake                    llm: claude-haiku-5-5 (tokens, cache reads/writes, cost)
├── rescreen                  500 customers, 0 tokens
└── triage
    └── alert ALT-xxxx-008    llm turns + tool runs: get_kyc, get_sanctions_entry, write_decision, submit_for_approval
```

Every llm run carries `usage_metadata` with input, output and cache tokens and the cost from our price
table, so LangSmith totals match the dashboard. On the Agent SDK backend, streamed usage snapshots can be
partial, so each query ends with a `*_reconcile` row that tops up to the SDK's final per-model totals.
By default only names, token counts and costs are sent: prompts, KYC data and tool payloads stay in the bank.
`CLEARMATCH_TRACE_CONTENT=1` sends them too; use it only with synthetic data.

## Code map

| File | Purpose |
| --- | --- |
| [clearmatch/config.py](clearmatch/config.py) | Models, prices, caps, paths |
| [clearmatch/matching.py](clearmatch/matching.py) | Transliteration, fuzzy match, identifier checks, decision rules |
| [clearmatch/tools.py](clearmatch/tools.py) | The pipeline and agent tools and their model-facing schemas |
| [clearmatch/llm.py](clearmatch/llm.py) | Model calls with safety limits and the kill switch, mock client |
| [clearmatch/sdk_backend.py](clearmatch/sdk_backend.py) | Claude Agent SDK backend: in-process MCP tools, kill-switch hook, per-response metering |
| [clearmatch/observe.py](clearmatch/observe.py) | LangSmith tracing: spans, llm runs with token usage and cost |
| [clearmatch/agent.py](clearmatch/agent.py) | Orchestrator and per-alert agent loop |
| [clearmatch/run.py](clearmatch/run.py) | Command line |
| [clearmatch/watch.py](clearmatch/watch.py) | Inbox watcher: starts a run for each notice dropped in the incoming folder |
| [clearmatch/eval.py](clearmatch/eval.py) | Scores runs against `data/answer_key.json` |
| [clearmatch/cases.py](clearmatch/cases.py) | Officer case work: queue, decisions, what would resolve a case, FIU report draft |
| [clearmatch/graph/](clearmatch/graph) | Graph intelligence: relationship records, live events, findings (see Graph Intelligence) |
| [app.py](app.py) | Streamlit entry point: shared sidebar and page navigation |
| [clearmatch/ui/pages/](clearmatch/ui/pages) | Pages: officer queue, runs, watchlist |
| [clearmatch/ui/case_view.py](clearmatch/ui/case_view.py) | One case: side-by-side comparison, reasoning, officer decision |
| [clearmatch/ui/labels.py](clearmatch/ui/labels.py) | Every label and date format the dashboard shows |
| [clearmatch/ui/workflow_view.py](clearmatch/ui/workflow_view.py) | Dashboard workflow views: pipeline, alert cards, activity feed, case history |
| [scripts/make_data.py](scripts/make_data.py) | Synthetic data generator |
| [tests/](tests) | Screening rules, case lifecycle, platform defaults, headless dashboard (`python -m pytest`) |

```
ClearMatch/
├── app.py                 Streamlit entry point (run from the project root)
├── clearmatch/            the package: pipeline, tools, models, storage
│   └── ui/                dashboard views
├── data/                  synthetic sample data: customers, notices, answer key, seed watchlist
├── scripts/               data and chart generators
├── tests/                 pytest suite
├── runtime/               created at run time, git-ignored: SQLite, kill flag, inbox of received notices
├── pyproject.toml         package metadata and pytest settings
└── requirements*.txt      pinned ranges for pip
```

## Notes

- Received notices are copied into `runtime/inbox/`; `data/notices/` holds only the sample notices. Drop a notice
  in `runtime/incoming/` instead to have the inbox watcher pick it up.
- Dates of birth are normalised to `YYYY-MM-DD`. One that cannot be read is stored blank, so every hit
  escalates instead of clearing; a swapped day and month, or one day apart, also escalates.
- Inside OneDrive the database and kill flag live in `%LOCALAPPDATA%\ClearMatch\runtime`, because
  OneDrive locks files while syncing. Override with `CLEARMATCH_RUNTIME_DIR`.
- Importing the Anthropic SDK can take about 10 seconds on a fresh Windows process. The dashboard
  imports it once at start, so open the dashboard before the demo.
- On the `api` backend, Sonnet calls use the server-side refusal fallback (`fallbacks: "default"`).
  Set `CLEARMATCH_FALLBACKS=0` to turn it off.
- Each Agent SDK query starts a Claude Code process, so intake takes about 14 seconds and a full
  designation about 1 minute. Alerts run 4 at a time.
