"""Model access with a cost meter, hard caps, a kill switch and a mock client.

Every model call goes through call_model(): it checks the kill switch and the budget first,
shrinks max_tokens to what the remaining budget can pay for, then logs tokens and cost.
"""
import json
import re
import threading
import time
from types import SimpleNamespace

import anthropic

from . import config, db, observe
from .matching import compare_identifiers, expected_decision


class BudgetExceeded(Exception):
    """Raised before a call that the remaining budget or turn cap cannot cover."""


class KillSwitch(Exception):
    """Raised when the operator has pressed the kill switch."""


def kill_requested() -> bool:
    return config.KILL_FILE.exists()


class Budget:
    """A dollar cap with an optional turn cap. Child budgets also charge their parent."""

    def __init__(self, name: str, cap_usd: float, turn_cap: int | None = None, parent: "Budget | None" = None):
        self.name, self.cap, self.turn_cap, self.parent = name, cap_usd, turn_cap, parent
        self.spent, self.turns = 0.0, 0
        self._lock = threading.Lock()

    def remaining(self) -> float:
        own = self.cap - self.spent
        return min(own, self.parent.remaining()) if self.parent else own

    def check(self) -> None:
        if self.turn_cap is not None and self.turns >= self.turn_cap:
            raise BudgetExceeded(f"{self.name} turn cap ({self.turn_cap}) reached")
        if self.parent and self.parent.remaining() <= 0:
            raise BudgetExceeded(f"{self.parent.name} cap (${self.parent.cap:.2f}) reached")
        if self.cap - self.spent <= 0:
            raise BudgetExceeded(f"{self.name} cap (${self.cap:.2f}) reached")

    def charge(self, cost: float, turn: bool = True) -> None:
        with self._lock:
            self.spent += cost
            self.turns += int(turn)
        if self.parent:
            with self.parent._lock:
                self.parent.spent += cost


def cost_of(model: str, usage) -> float:
    p = config.PRICES.get(model, config.PRICES[config.SONNET])
    return (
        (getattr(usage, "input_tokens", 0) or 0) * p["in"]
        + (getattr(usage, "output_tokens", 0) or 0) * p["out"]
        + (getattr(usage, "cache_read_input_tokens", 0) or 0) * p["cache_read"]
        + (getattr(usage, "cache_creation_input_tokens", 0) or 0) * p["cache_write"]
    ) / 1_000_000


def _estimate_tokens(*parts) -> int:
    """Rough pre-call input size (about 4 characters per token) used only to size max_tokens."""
    return len(json.dumps(parts, default=str)) // 4


_fallbacks_enabled = config.ENABLE_FALLBACKS


def call_model(client, *, mock: bool, model: str, run_id: str, alert_id: str | None, step: str,
               budget: Budget, system, messages: list, tools: list | None = None,
               output_config: dict | None = None):
    global _fallbacks_enabled
    if kill_requested():
        raise KillSwitch("Kill switch is on")
    budget.check()

    price = config.PRICES[model]
    est_input_cost = _estimate_tokens(system, messages, tools) * price["in"] / 1_000_000
    affordable = int((budget.remaining() - est_input_cost) / price["out"] * 1_000_000)
    max_tokens = min(config.MAX_TOKENS[model], affordable)
    if max_tokens < config.MIN_AFFORDABLE_OUTPUT_TOKENS:
        raise BudgetExceeded(f"{budget.name}: ${budget.remaining():.4f} left cannot cover another call")

    params = {
        "model": model,
        "max_tokens": max_tokens,
        "system": system,
        "messages": messages,
        "output_config": {"effort": config.EFFORT[model], **(output_config or {})},
    }
    if tools:
        params["tools"] = tools

    with observe.llm_call(step, model, inputs={"step": step, "last_message": summarise(messages[-1]),
                                                "max_tokens": max_tokens, "mock": mock}) as record:
        if model == config.SONNET and _fallbacks_enabled and not mock:
            try:
                response = client.beta.messages.create(
                    **params, betas=["server-side-fallback-2026-07-01"], fallbacks="default"
                )
            except anthropic.BadRequestError as e:
                _fallbacks_enabled = False
                db.audit(run_id, "system", "fallbacks_disabled", {"error": str(e)[:300]}, alert_id=alert_id)
                response = client.messages.create(**params)
        else:
            response = client.messages.create(**params)

        served = getattr(response, "model", model) or model
        cost = cost_of(served if served in config.PRICES else model, response.usage)
        record(served, response.usage, cost,
               {"stop_reason": response.stop_reason, "content": [summarise_block(b) for b in response.content]})
    budget.charge(cost)
    u = response.usage
    db.log_cost(run_id, alert_id, step, model, served, getattr(u, "input_tokens", 0) or 0,
                getattr(u, "output_tokens", 0) or 0, getattr(u, "cache_read_input_tokens", 0) or 0,
                getattr(u, "cache_creation_input_tokens", 0) or 0, cost, mock)
    return response


def summarise_block(block) -> dict | None:
    """A trace-friendly view of one content block (text, tool call, tool result); thinking is skipped."""
    kind = block.get("type") if isinstance(block, dict) else getattr(block, "type", None)
    get = (lambda k: block.get(k)) if isinstance(block, dict) else (lambda k: getattr(block, k, None))
    if kind == "text":
        return {"text": (get("text") or "")[:2000]}
    if kind == "tool_use":
        return {"tool_use": get("name"), "input": get("input")}
    if kind == "tool_result":
        return {"tool_result": str(get("content"))[:2000], "is_error": bool(get("is_error"))}
    return None


def summarise(message: dict) -> list | str:
    content = message.get("content")
    if isinstance(content, str):
        return content[:2000]
    return [s for s in (summarise_block(b) for b in content or []) if s]


def make_client(mock: bool):
    return MockClient() if mock else anthropic.Anthropic()


# ---------------------------------------------------------------- mock client

class MockClient:
    """Deterministic stand-in for the API: same call shape, rule-based answers, synthetic usage.

    Used for development without a key and as the on-stage fallback. Runs are labelled MOCK.
    """

    def __init__(self):
        self.messages = SimpleNamespace(create=self._create)
        self.beta = SimpleNamespace(messages=SimpleNamespace(create=self._create))
        self._n = 0
        self._lock = threading.Lock()

    def _id(self) -> str:
        with self._lock:
            self._n += 1
            return f"toolu_mock_{self._n:05d}"

    def _create(self, **kw):
        time.sleep(0.4)
        if kw.get("output_config", {}).get("format"):
            out = self._intake(kw["messages"][0]["content"])
            content = [SimpleNamespace(type="text", text=json.dumps(out))]
            return self._response(kw, content, "end_turn", len(content[0].text))
        return self._triage(kw)

    @staticmethod
    def _response(kw, content, stop, out_chars):
        in_tokens = len(json.dumps([kw.get("system"), kw.get("messages"), kw.get("tools")], default=str)) // 4
        usage = SimpleNamespace(input_tokens=in_tokens, output_tokens=60 + out_chars // 4,
                                cache_read_input_tokens=0, cache_creation_input_tokens=0)
        return SimpleNamespace(content=content, stop_reason=stop, usage=usage, model=kw["model"])

    @staticmethod
    def _intake(text: str) -> dict:
        def field(label):
            m = re.search(rf"^{label}:\s*(.+)$", text, re.M)
            return m.group(1).strip() if m else ""

        name = field("Name")
        if "," in name:
            last, first = [p.strip() for p in name.split(",", 1)]
            name = f"{first} {last}"
        aliases = [a.strip() for a in re.split(r"\([a-z]\)", field("Also known as")) if a.strip()]
        dob_raw = field("Date of birth")
        months = {m: i for i, m in enumerate(
            ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], 1)}
        m = re.match(r"(\d{1,2})\s+([A-Za-z]{3})\w*\s+(\d{4})", dob_raw)
        dob = f"{m.group(3)}-{months[m.group(2).lower()]:02d}-{int(m.group(1)):02d}" if m else ""
        bad = any(tok in text for tok in ("ILLEGIBLE", "##", "??"))
        return {
            "primary_name": "" if bad else name,
            "aliases": [] if bad else aliases,
            "dob": dob,
            "nationality": field("Nationality") if not bad else "",
            "id_numbers": [field("Passport no")] if field("Passport no") and not bad else [],
            "list_name": "UN Security Council Consolidated List",
            "reference": field("Designation reference"),
            "parse_confidence": "low" if bad else "high",
            "problems": "Name, DOB and identifiers are illegible or missing" if bad else "",
        }

    def _triage(self, kw):
        msgs = kw["messages"]
        first = msgs[0]["content"]
        alert = json.loads(re.search(r"ALERT_JSON: (\{.*\})", first).group(1))
        last = msgs[-1]["content"]
        if isinstance(last, str):
            content = [
                SimpleNamespace(type="text", text="Pulling the KYC record and the sanctions entry."),
                SimpleNamespace(type="tool_use", id=self._id(), name="get_kyc",
                                input={"customer_id": alert["customer_id"]}),
                SimpleNamespace(type="tool_use", id=self._id(), name="get_sanctions_entry",
                                input={"entry_id": alert["entry_id"]}),
            ]
            return self._response(kw, content, "tool_use", 120)

        results = [json.loads(r["content"]) for r in last if r.get("type") == "tool_result" and not r.get("is_error")]
        kyc = next((r for r in results if "customer_id" in r and "full_name" in r), None)
        entry = next((r for r in results if "primary_name" in r), None)
        if kyc and entry:
            cmp = compare_identifiers(kyc, entry)
            decision = expected_decision(cmp)
            evidence = [
                f"DOB: customer {kyc['dob'] or 'missing'} vs entry {entry['dob'] or 'missing'} ({cmp['dob']})",
                f"ID: customer {kyc['passport_no'] or kyc['nic'] or 'missing'} vs entry "
                f"{', '.join(entry['id_numbers']) or 'missing'} ({cmp['id']})",
                f"Nationality: customer {kyc['nationality'] or 'missing'} vs entry "
                f"{entry['nationality'] or 'missing'} ({cmp['nationality']})",
            ]
            reason = {
                "CLEAR": "Name is similar but the date of birth or ID clearly differs from the designated person.",
                "ESCALATE": "Name is similar and key identifiers are missing or partial; a human must review.",
                "RECOMMEND_FREEZE": "Date of birth and passport or nationality match the designated person.",
            }[decision]
            risk = {"CLEAR": 10, "ESCALATE": 60, "RECOMMEND_FREEZE": 95}[decision]
            content = [SimpleNamespace(type="tool_use", id=self._id(), name="write_decision",
                                       input={"alert_id": alert["alert_id"], "decision": decision, "reason": reason,
                                              "evidence": evidence, "risk_score": risk})]
            if decision == "RECOMMEND_FREEZE":
                content.append(SimpleNamespace(type="tool_use", id=self._id(), name="submit_for_approval",
                                               input={"alert_id": alert["alert_id"]}))
            return self._response(kw, content, "tool_use", 400)
        return self._response(kw, [SimpleNamespace(type="text", text="Done.")], "end_turn", 10)
