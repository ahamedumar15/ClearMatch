"""LangSmith tracing: one trace per designation, for every backend.

Trace tree:  designation run > intake / rescreen / triage > alert > model call (llm) and tool call (tool).
Every model call carries its exact token counts (including cache reads and writes) and the cost from
our price table, so LangSmith shows the same numbers as the dashboard.

Off unless LANGSMITH_TRACING=true and LANGSMITH_API_KEY are set. By default only names, tokens and costs are
sent: prompts, KYC data and tool payloads stay in the bank. CLEARMATCH_TRACE_CONTENT=1 sends them too.
"""
import os
from contextlib import contextmanager

from . import config


def enabled() -> bool:
    return os.environ.get("LANGSMITH_TRACING", "").lower() == "true" and bool(os.environ.get("LANGSMITH_API_KEY"))


def project() -> str:
    return os.environ.get("LANGSMITH_PROJECT") or "clearmatch"


def _content(payload):
    if os.environ.get("CLEARMATCH_TRACE_CONTENT", "0") != "1":
        return {"redacted": True}
    return payload


@contextmanager
def span(name: str, run_type: str = "chain", *, inputs: dict | None = None, metadata: dict | None = None,
         tags: list[str] | None = None, parent=None):
    """A LangSmith run around a block. Yields the RunTree, or None when tracing is off."""
    if not enabled():
        yield None
        return
    from langsmith import trace

    kwargs = {"inputs": _content(inputs or {}), "metadata": metadata, "tags": tags, "project_name": project()}
    if parent is not None:
        kwargs["parent"] = parent
    with trace(name, run_type, **kwargs) as run:
        yield run


def set_outputs(run, outputs: dict) -> None:
    if run is not None:
        run.set(outputs=_content(outputs))


def usage_metadata(model: str, usage, cost_usd: float) -> dict:
    """LangSmith usage block: total input tokens with a cache breakdown, plus our computed costs."""
    get = (lambda k: (usage.get(k) if isinstance(usage, dict) else getattr(usage, k, 0)) or 0)
    fresh, out = get("input_tokens"), get("output_tokens")
    cache_read, cache_write = get("cache_read_input_tokens"), get("cache_creation_input_tokens")
    price = config.PRICES.get(model, config.PRICES[config.SONNET])
    output_cost = out * price["out"] / 1_000_000
    total_in = fresh + cache_read + cache_write
    return {
        "input_tokens": total_in,
        "output_tokens": out,
        "total_tokens": total_in + out,
        "input_token_details": {"cache_read": cache_read, "cache_creation": cache_write},
        "input_cost": round(cost_usd - output_cost, 8),
        "output_cost": round(output_cost, 8),
        "total_cost": round(cost_usd, 8),
    }


@contextmanager
def llm_call(step: str, model: str, *, inputs: dict | None = None, parent=None):
    """Wraps one model call. Call record(...) inside the block once the usage is known."""
    with span(model, "llm", inputs=inputs, parent=parent,
              metadata={"ls_provider": "anthropic", "ls_model_name": model, "step": step}) as run:
        def record(served: str, usage, cost_usd: float, outputs: dict | None = None) -> None:
            if run is None:
                return
            run.set(outputs=_content(outputs or {}), usage_metadata=usage_metadata(served, usage, cost_usd),
                    metadata={"ls_model_name": served})
        yield record


def trace_url(run) -> str | None:
    """Link to this trace in the LangSmith UI, or None when tracing is off or the lookup fails."""
    if run is None:
        return None
    try:
        return run.get_url()
    except Exception:
        return None


def current_run():
    """The active LangSmith run in this context (to pass as an explicit parent across tasks)."""
    if not enabled():
        return None
    from langsmith.run_helpers import get_current_run_tree

    return get_current_run_tree()


def flush() -> None:
    """Send buffered traces before a command-line process exits."""
    if not enabled():
        return
    try:
        from langsmith.run_trees import get_cached_client

        get_cached_client().flush()
    except Exception:
        pass
