"""Claude Agent SDK backend: the same intake and triage, run through Claude Code.

Authenticates with CLAUDE_CODE_OAUTH_TOKEN (from `claude setup-token`) or an existing Claude Code login.
The four Stage 3 tools are served from an in-process MCP server, one per alert, so each agent can
only touch its own alert. Built-in Claude Code tools are switched off and user settings, plugins and
hooks are not loaded. Cost is metered per model response from token counts, priced with our table.
"""
import asyncio
import json
import sys
from types import SimpleNamespace

from claude_agent_sdk import (
    AssistantMessage,
    ClaudeAgentOptions,
    HookMatcher,
    ResultError,
    ResultMessage,
    TextBlock,
    ToolUseBlock,
    create_sdk_mcp_server,
    query,
    tool,
)

from . import config, db, llm, observe, tools

_default_unraisable = sys.unraisablehook


def _quiet_closed_pipe(unraisable) -> None:
    """Windows asyncio prints pipe errors when finished CLI transports are garbage-collected."""
    msg = str(unraisable.exc_value)
    if isinstance(unraisable.exc_value, (ValueError, RuntimeError)) and (
            "closed pipe" in msg or "Event loop is closed" in msg):
        return
    _default_unraisable(unraisable)


if sys.platform == "win32":
    sys.unraisablehook = _quiet_closed_pipe

SERVER = "clearmatch"
TOOL_NAMES = [f"mcp__{SERVER}__{spec['name']}" for spec in tools.AGENT_TOOLS]
CAP_SUBTYPES = ("error_max_turns", "error_max_budget_usd", "error_max_structured_output_retries")


async def _kill_switch_hook(input_data, tool_use_id, context):
    """PreToolUse hook: once the kill switch is on, every tool call is denied."""
    if llm.kill_requested():
        return {"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                                       "permissionDecisionReason": "Kill switch is on"}}
    return {}


def _options(model: str, system: str, *, max_turns: int, budget_usd: float, **extra) -> ClaudeAgentOptions:
    return ClaudeAgentOptions(
        model=model,
        system_prompt=system,
        max_turns=max_turns,
        max_budget_usd=max(budget_usd, 0.0001),
        effort=config.EFFORT[model],
        tools=[],                   # no Bash, Read, Write, web or other built-ins
        setting_sources=[],         # ignore the user's CLAUDE.md, plugins, hooks and settings
        permission_mode="dontAsk",  # anything not pre-approved is denied, nobody is prompted
        # Only our MCP server: without these, Claude Code also loads the account's claude.ai
        # connectors (Gmail, Drive, ...), about 2,700 extra tokens on every call.
        extra_args={"strict-mcp-config": None},
        env={"ENABLE_CLAUDEAI_MCP_SERVERS": "false"},
        cwd=str(config.ROOT),
        hooks={"PreToolUse": [HookMatcher(matcher=None, hooks=[_kill_switch_hook])]},
        **extra,
    )


def _summarise(content) -> list[dict]:
    out = []
    for block in content or []:
        if isinstance(block, TextBlock):
            out.append({"text": block.text[:2000]})
        elif isinstance(block, ToolUseBlock):
            out.append({"tool_use": block.name, "input": block.input})
    return out


USAGE_KEYS = ("input_tokens", "output_tokens", "cache_read_input_tokens", "cache_creation_input_tokens")
MODEL_USAGE_KEYS = {"input_tokens": "inputTokens", "output_tokens": "outputTokens",
                    "cache_read_input_tokens": "cacheReadInputTokens",
                    "cache_creation_input_tokens": "cacheCreationInputTokens"}


class _Meter:
    """Logs cost rows and LangSmith llm runs for one Agent SDK query.

    Streamed assistant messages carry usage snapshots that can be partial, and one response can span
    several messages. So each message logs only the growth over what its response already logged, and
    reconcile() tops up to the SDK's final per-model totals. The sum always matches the SDK's count.
    """

    def __init__(self, run_id: str, alert_id: str | None, budget: llm.Budget, step: str, model: str, trace=None):
        self.run_id, self.alert_id, self.budget, self.step, self.model = run_id, alert_id, budget, step, model
        self.trace = trace
        self._by_response: dict = {}  # response id -> usage already logged for it
        self._by_model: dict = {}     # served model -> usage already logged for it

    def _log(self, served: str, delta: dict, step: str, new_turn: bool, outputs: dict) -> None:
        u = SimpleNamespace(**delta)
        cost = llm.cost_of(served if served in config.PRICES else self.model, u)
        self.budget.charge(cost, turn=new_turn)
        with observe.llm_call(step, self.model, inputs={"step": step, "backend": "agent_sdk"}, parent=self.trace) as rec:
            rec(served, u, cost, outputs)
        db.log_cost(self.run_id, self.alert_id, step, self.model, served, *(delta[k] for k in USAGE_KEYS), cost, False)
        logged = self._by_model.setdefault(served, dict.fromkeys(USAGE_KEYS, 0))
        for k in USAGE_KEYS:
            logged[k] += delta[k]

    def record(self, msg: AssistantMessage) -> None:
        if not msg.usage:
            return
        key = msg.message_id or msg.uuid or id(msg)
        now = {k: msg.usage.get(k) or 0 for k in USAGE_KEYS}
        before = self._by_response.get(key)
        delta = {k: max(now[k] - (before[k] if before else 0), 0) for k in USAGE_KEYS}
        self._by_response[key] = {k: max(now[k], before[k] if before else 0) for k in USAGE_KEYS}
        if any(delta.values()):
            new_turn = before is None
            step = f"{self.step}_{self.budget.turns + int(new_turn)}"
            self._log(msg.model or self.model, delta, step, new_turn, {"content": _summarise(msg.content)})

    def reconcile(self, result: ResultMessage) -> None:
        """Top up to the SDK's authoritative per-model totals once the query has finished."""
        for served, mu in (result.model_usage or {}).items():
            logged = self._by_model.get(served, dict.fromkeys(USAGE_KEYS, 0))
            delta = {k: max((mu.get(MODEL_USAGE_KEYS[k]) or 0) - logged[k], 0) for k in USAGE_KEYS}
            if any(delta.values()):
                self._log(served, delta, f"{self.step}_reconcile", False,
                          {"note": "top-up from streamed snapshots to the SDK's final usage"})


async def _close(gen) -> None:
    try:
        await gen.aclose()
    except Exception:
        pass


# ---------------------------------------------------------------- Stage 1: intake

async def _intake(notice: dict, run_id: str, run_budget: llm.Budget) -> dict | None:
    from .agent import INTAKE_SCHEMA, INTAKE_SYSTEM

    budget = llm.Budget("intake", config.ALERT_COST_CAP_USD, parent=run_budget)
    meter = _Meter(run_id, None, budget, "intake_extract", config.HAIKU, trace=observe.current_run())
    options = _options(config.HAIKU, INTAKE_SYSTEM, max_turns=3, budget_usd=budget.remaining(),
                       output_format={"type": "json_schema", "schema": INTAKE_SCHEMA})
    result = None
    gen = query(prompt=notice["text"], options=options)
    try:
        async for msg in gen:
            if isinstance(msg, AssistantMessage):
                meter.record(msg)
            elif isinstance(msg, ResultMessage):
                meter.reconcile(msg)
                result = msg
    except ResultError as e:
        if e.subtype not in CAP_SUBTYPES:
            raise
        db.audit(run_id, "agent", "intake_escalated", {"why": f"Agent SDK stopped: {e.subtype}"})
        return None
    finally:
        await _close(gen)
    if result is not None:
        db.audit(run_id, "agent", "sdk_result", {"step": "intake", "subtype": result.subtype,
                                                 "turns": result.num_turns, "sdk_cost_usd": result.total_cost_usd})
    return result.structured_output if result is not None else None


def intake(notice: dict, run_id: str, run_budget: llm.Budget) -> dict | None:
    """Return the extracted entry dict (not yet confidence-checked), or None if the SDK gave up."""
    return asyncio.run(_intake(notice, run_id, run_budget))


# ---------------------------------------------------------------- Stage 3: triage

def _alert_server(alert: dict, run_id: str, state: dict):
    from .agent import _scoped_args

    def make(spec: dict):
        name = spec["name"]

        @tool(name, spec["description"], spec["input_schema"])
        async def handler(args: dict) -> dict:
            try:
                # Explicit parent: the SDK runs handlers on its own tasks, outside the alert's trace context.
                with observe.span(name, "tool", inputs=dict(args), parent=state.get("trace")) as tool_run:
                    scoped = _scoped_args(name, args, alert)
                    out = tools.execute_agent_tool(name, scoped, run_id)
                    observe.set_outputs(tool_run, out)
                db.audit(run_id, "agent", f"tool:{name}", {"input": scoped}, alert_id=alert["alert_id"])
                row = db.fetch_one("SELECT decision, status FROM alerts WHERE alert_id = ?", (alert["alert_id"],))
                if row["decision"] and row["status"] != "AWAITING_SUBMISSION":
                    state["done"] = True
                return {"content": [{"type": "text", "text": json.dumps(out, default=str)}]}
            except Exception as e:  # tool errors go back to the model
                db.audit(run_id, "agent", f"tool_error:{name}", {"error": str(e)}, alert_id=alert["alert_id"])
                return {"content": [{"type": "text", "text": f"Error: {e}"}], "is_error": True}

        return handler

    return create_sdk_mcp_server(name=SERVER, version="1.0.0", tools=[make(s) for s in tools.AGENT_TOOLS])


async def _triage(alert: dict, run_id: str, run_budget: llm.Budget, gate: asyncio.Semaphore) -> None:
    from .agent import alert_outcome, alert_prompt

    async with gate:
        with observe.span(f"alert {alert['alert_id']}", inputs={"prompt": alert_prompt(alert)},
                          metadata={"alert_id": alert["alert_id"], "customer_id": alert["customer_id"],
                                    "route_model": alert["route_model"]}) as trace:
            await _triage_alert(alert, run_id, run_budget, trace)
            observe.set_outputs(trace, alert_outcome(alert["alert_id"]))


async def _triage_alert(alert: dict, run_id: str, run_budget: llm.Budget, trace) -> None:
    from .agent import TRIAGE_SYSTEM, alert_prompt

    alert_id, model = alert["alert_id"], alert["route_model"]
    budget = llm.Budget(f"alert {alert_id}", config.ALERT_COST_CAP_USD, config.ALERT_TURN_CAP, parent=run_budget)
    stop_note = cap_hit = None
    state = {"done": False, "trace": trace}
    try:
        if llm.kill_requested():
            raise llm.KillSwitch("Kill switch is on")
        budget.check()
        db.update_alert(alert_id, status="IN_REVIEW")
        db.audit(run_id, "agent", "triage_started", {"model": model, "backend": "agent_sdk"}, alert_id=alert_id)
        options = _options(model, TRIAGE_SYSTEM, max_turns=config.ALERT_TURN_CAP, budget_usd=budget.remaining(),
                           mcp_servers={SERVER: _alert_server(alert, run_id, state)}, allowed_tools=TOOL_NAMES)
        meter = _Meter(run_id, alert_id, budget, "triage_turn", model, trace=trace)
        gen = query(prompt=alert_prompt(alert), options=options)
        try:
            async for msg in gen:
                if isinstance(msg, AssistantMessage):
                    meter.record(msg)
                elif isinstance(msg, ResultMessage):
                    meter.reconcile(msg)
                    db.audit(run_id, "agent", "sdk_result", {"subtype": msg.subtype, "turns": msg.num_turns,
                                                             "sdk_cost_usd": msg.total_cost_usd}, alert_id=alert_id)
                # No early exit after the decision: the query runs to its result so every billed
                # token is counted (the closing turn is short and mostly cache reads).
                if llm.kill_requested():
                    raise llm.KillSwitch("Kill switch is on")
                if budget.remaining() <= 0:
                    raise llm.BudgetExceeded(f"{budget.name} cap (${budget.cap:.2f}) reached")
        finally:
            await _close(gen)
    except llm.KillSwitch:
        stop_note = "Run stopped by the kill switch before a decision"
        db.audit(run_id, "operator", "kill_switch_honoured", None, alert_id=alert_id)
    except llm.BudgetExceeded as e:
        stop_note, cap_hit = f"Cap hit: {e}", str(e)
        db.audit(run_id, "agent", "cap_hit", {"cap": str(e), "spent_usd": round(budget.spent, 6)}, alert_id=alert_id)
    except ResultError as e:
        if e.subtype in CAP_SUBTYPES and not state["done"]:
            stop_note, cap_hit = f"Cap hit: {e.subtype}", e.subtype
        elif not state["done"]:
            stop_note = f"Agent SDK error ({e.subtype}); needs human review"
        db.audit(run_id, "agent", "sdk_error", {"subtype": e.subtype, "errors": getattr(e, "errors", None)},
                 alert_id=alert_id)
    except Exception as e:  # never leave an alert silently open
        stop_note = f"Agent SDK error ({e.__class__.__name__}); needs human review"
        db.audit(run_id, "system", "internal_error", {"error": str(e)[:300]}, alert_id=alert_id)
    tools.finalize_alert(alert_id, run_id, spent_usd=budget.spent, turns=budget.turns,
                         stop_note=stop_note, cap_hit=cap_hit)


def triage_all(alerts: list[dict], run_id: str, run_budget: llm.Budget) -> None:
    async def main() -> None:
        gate = asyncio.Semaphore(config.TRIAGE_WORKERS)
        await asyncio.gather(*(_triage(a, run_id, run_budget, gate) for a in alerts))

    asyncio.run(main())
