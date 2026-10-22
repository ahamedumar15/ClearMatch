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
| **Officer queue** (landing page) | Every alert waiting for an officer, across all runs: freeze recommendations first, then the longest waiting. Open a case to decide it |
| **Runs** | Each notice received: the 5-step pipeline live, a safety band (kill switch, agents stopped by a limit), name-hit cards, a live activity feed, the alerts table, any case, and the run's audit trail in plain language |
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
