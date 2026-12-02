from dataclasses import asdict, replace
import json
from os import environ
import re
from time import monotonic
from urllib.error import HTTPError

from pydantic import BaseModel, ConfigDict

from geo_insight.agent.budgets import AttemptRequest, BudgetExceeded, BudgetPolicy, Usage
from geo_insight.agent.models import (ModelReply, ModelRequest, ModelService, ProviderGrant, ScriptedProvider,
                                      ToolExchange, ToolOption, probe_payload_digest)
from geo_insight.agent.providers import DashScopeProvider, DeepSeekProvider
from geo_insight.agent.run_store import RunService
from geo_insight.agent.search import DoubaoSearchProvider, SYNTHETIC_PUBLIC_QUERY
from geo_insight.casework.questions import QuestionService
from geo_insight.core.access import Actor, Ref, Role, require_role
from geo_insight.evidence.store import EvidenceStore, RawDocument


class ProbeShape(BaseModel):
    model_config = ConfigDict(extra="forbid")
    goal: str
    evidence_ids: list[str]


DASHSCOPE_MODEL = "qwen3.5-flash-2026-02-23"
DASHSCOPE_FLASH_MODEL = "deepseek-v4.1-flash-1017"
DEEPSEEK_MODEL = "deepseek-flash"
PROBE_CALL_LIMIT = 6
DEEPSEEK_PROBE_INPUT = 2048
PROBE_MAX_OUTPUT = 128
DEEPSEEK_PEAK_RATES = (2_000_000, 8_000_000)
DEEPSEEK_PROBE_COST = PROBE_CALL_LIMIT * (
    DEEPSEEK_PROBE_INPUT * DEEPSEEK_PEAK_RATES[0] + PROBE_MAX_OUTPUT * DEEPSEEK_PEAK_RATES[1]
) // 1_000_000
_MODEL_PROBE_CHECKS = (
    "probe-text", "probe-json", "probe-native-tool", "probe-replan-after-failure",
    "probe-gap-tool-selection", "probe-multiturn-final",
)
TEXT_PROBE = "Reply with exactly GEO_READY. No punctuation. This is a synthetic capability probe."
JSON_PROBE = 'For this synthetic probe, return this JSON object: {"goal":"verify","evidence_ids":[]}.'
TOOL_PROBE = ('Synthetic fixture only. For query "synthetic example": first call lookup_fixture; if it returns '
              'unavailable, switch to fallback_catalog without retrying; if fallback reports missing scope, call verify_scope. '
              'When it returns a verified evidence_id, finish with JSON: goal verify and evidence_ids containing that one ID.')


def _consume_grant(runs: RunService, actor: Actor, provider: str, grant_id: str) -> None:
    with runs.store.transaction() as con:
        consumed = con.execute("INSERT INTO consumed_probe_grants VALUES (?, ?, ?) ON CONFLICT DO NOTHING",
                               (actor.project_id, provider, grant_id))
        if not consumed.rowcount:
            raise PermissionError("This probe authorization was already used")


def _consume_free_grant(runs: RunService, actor: Actor, provider: str, grant_id: str | None,
                        provider_no_overage: bool) -> None:
    if not provider_no_overage or not grant_id or not re.fullmatch(r"[a-zA-Z0-9_.-]{8,80}", grant_id):
        raise PermissionError("Confirm provider-side free-only mode and use a one-use local grant label")
    _consume_grant(runs, actor, provider, grant_id)


def run_model_probe(runs: RunService, actor: Actor, snapshot: Ref, budget: BudgetPolicy, provider_name: str,
                    free_only_tokens: int | None = None, dashscope_model: str = DASHSCOPE_MODEL, *,
                    grant_id: str | None = None, provider_no_overage: bool = False,
                    approved_cost_micros: int | None = None) -> dict:
    require_role(actor, Role.OPERATOR)
    if provider_name == "fixture":
        run = runs.create_run(actor, snapshot, budget)
        runs.admit_tasks(actor, run, ("probe",))
        provider = ScriptedProvider([ModelReply("fixture", {"goal": "probe", "evidence_ids": []}, (), 5, 4)])
        request = ModelRequest("probe-1", "probe", "fixture", "Return JSON for the fixture.",
                               64, 32, response_schema=ProbeShape)
        reply = ModelService(runs, provider, ProviderGrant()).call_model(actor, run, request)
        return {"mode": "fixture", "run_id": run.object_id, "reply": asdict(reply)}

    reserve_input, reserve_output = 1024, PROBE_MAX_OUTPUT
    calls_limit = PROBE_CALL_LIMIT
    if provider_name == "dashscope":
        if dashscope_model not in {DASHSCOPE_MODEL, DASHSCOPE_FLASH_MODEL}:
            raise PermissionError("DashScope model is outside the verified probe profile")
        if free_only_tokens is None or free_only_tokens < calls_limit * (reserve_input + reserve_output):
            raise PermissionError("DashScope requires verified free-only quota for this exact Beijing model")
        model = dashscope_model
        base = environ.get("DASHSCOPE_BASE_URL", "https://dashscope.aliyuncs.com/compatible-mode/v1").rstrip("/")
        if "dashscope-intl" in base:
            raise PermissionError("Free-only probe is limited to the verified Beijing deployment")
        provider = DashScopeProvider(base + "/chat/completions", environ.get("DASHSCOPE_API_KEY", ""))
        budget = replace(budget, cost_limit_micros=0, tokens=min(budget.tokens, calls_limit * (reserve_input + reserve_output)))
        rates = (0, 0)
    elif provider_name == "deepseek":
        if type(approved_cost_micros) is not int or approved_cost_micros < DEEPSEEK_PROBE_COST:
            raise PermissionError(f"DeepSeek requires a separately approved budget of at least {DEEPSEEK_PROBE_COST} micro-yuan")
        if not grant_id or not re.fullmatch(r"[a-zA-Z0-9_.-]{8,80}", grant_id):
            raise PermissionError("DeepSeek requires a one-use grant label for this approved budget")
        if budget.cost_limit_micros is not None and budget.cost_limit_micros < DEEPSEEK_PROBE_COST:
            raise PermissionError("Frozen budget configuration is below the DeepSeek probe reservation")
        reserve_input = DEEPSEEK_PROBE_INPUT
        token_ceiling = calls_limit * (reserve_input + reserve_output)
        if budget.tokens < token_ceiling or budget.tasks < 1:
            raise PermissionError("Frozen task or token budget is below the DeepSeek probe reservation")
        model = DEEPSEEK_MODEL
        provider = DeepSeekProvider(environ.get("DEEPSEEK_API_KEY", ""))
        budget = replace(budget, cost_limit_micros=DEEPSEEK_PROBE_COST, tokens=token_ceiling)
        rates = DEEPSEEK_PEAK_RATES
    else:
        raise ValueError("Unknown probe provider")

    if actor.project_id != "geo-case":
        raise PermissionError("External probe authorization is limited to project geo-case")
    if provider_name == "deepseek":
        QuestionService(runs.store).read(actor, snapshot)
        _consume_grant(runs, actor, "deepseek:" + model, grant_id)
    else:
        _consume_free_grant(runs, actor, "dashscope:" + model, grant_id, provider_no_overage)
    run = runs.create_run(actor, snapshot, budget)
    runs.admit_tasks(actor, run, ("probe",))
    results = []

    def invoke(check, text, validate, **options):
        request = ModelRequest(check, "probe", model, text, reserve_input, reserve_output, **options)
        grant = ProviderGrant(external_allowed=True, model=model, input_micros_per_million=rates[0],
                              output_micros_per_million=rates[1], approved_probe_hashes=frozenset({probe_payload_digest(request)}))
        start = monotonic()
        try:
            reply = ModelService(runs, provider, grant).call_model(actor, run, request)
            passed = validate(reply)
            outcome = {"passed": passed, "input_tokens": reply.input_tokens, "output_tokens": reply.output_tokens}
        except (BudgetExceeded, OSError, ValueError, RuntimeError, KeyError, IndexError, TypeError) as error:
            outcome = {"passed": False, "error_type": type(error).__name__}
            if isinstance(error, HTTPError):
                outcome["http_status"] = error.code
                try:
                    payload = json.loads(error.read(8192))
                    details = payload.get("error") or payload
                    code = details.get("code")
                    if isinstance(code, str) and re.fullmatch(r"[A-Za-z][A-Za-z._]{1,47}", code):
                        outcome["provider_code"] = code
                    message = details.get("message", "")
                    if isinstance(message, str):
                        diagnostics = ("enable_search", "enable_thinking", "stream", "response_format", "workspace", "api key",
                                       "model", "scope", "domain", "host", "openai", "request", "parameter", "permission", "support")
                        outcome["diagnostic_fields"] = [item for item in diagnostics if item in message.lower()]
                except (ValueError, AttributeError, OSError):
                    pass
            reply = None
        with runs.store.connection() as con:
            effect = runs._attempt(con, run, check)
        if effect is not None:
            outcome["ledger_state"] = effect["state"]
            if effect["state"] in {"unknown", "overrun"}:
                outcome["passed"] = False
        results.append({"check": check, "elapsed_ms": round((monotonic() - start) * 1000), **outcome})
        return reply if outcome["passed"] else None

    text_reply = invoke("probe-text", TEXT_PROBE, lambda reply: reply.text.strip() == "GEO_READY", plain_text=True)
    if text_reply is not None:
        invoke("probe-json", JSON_PROBE, lambda reply: reply.structured == {"goal": "verify", "evidence_ids": []},
               response_schema=ProbeShape)
    if text_reply is not None and results[-1].get("ledger_state") == "settled":
        tools = (ToolOption("lookup_fixture", {"query": str}, "Look up the initial synthetic fixture."),
                 ToolOption("fallback_catalog", {"query": str}, "Find a synthetic fallback when the initial fixture is unavailable."),
                 ToolOption("verify_scope", {"query": str}, "Resolve missing synthetic scope after a partial result."))
        outcomes = (
            ("probe-native-tool", "lookup_fixture", '{"status":"unavailable"}'),
            ("probe-replan-after-failure", "fallback_catalog", '{"status":"partial","missing":"scope"}'),
            ("probe-gap-tool-selection", "verify_scope", '{"status":"verified","evidence_id":"synthetic-scope-ok"}'),
        )
        history = ()
        for check, wanted, returned in outcomes:
            reply = invoke(check, TOOL_PROBE, lambda item: item.tool_calls[0].name == wanted
                           and item.tool_calls[0].arguments == {"query": "synthetic example"}
                           and bool(re.fullmatch(r"[A-Za-z0-9_-]{1,128}", item.tool_calls[0].call_id or ""))
                           and item.tool_calls[0].call_id not in {turn.call.call_id for turn in history},
                           tool_options=tools, tool_history=history)
            if reply is None:
                break
            history += (ToolExchange(reply.tool_calls[0], returned),)
        if len(history) == len(outcomes):
            invoke("probe-multiturn-final", TOOL_PROBE,
                   lambda item: item.structured == {"goal": "verify", "evidence_ids": ["synthetic-scope-ok"]},
                   response_schema=ProbeShape, tool_history=history, allowed_evidence_ids=frozenset({"synthetic-scope-ok"}))
    with runs.store.connection() as con:
        effects = con.execute("SELECT state, cost FROM run_attempts WHERE project_id=? AND run_id=?",
                              (actor.project_id, run.object_id)).fetchall()
    estimated_cost = None if any(row["state"] == "unknown" for row in effects) else sum(row["cost"] for row in effects)
    seen = {result["check"] for result in results}
    return {"mode": "live_synthetic_probe", "provider": provider_name, "model": model, "run_id": run.object_id,
            "cost_ceiling_micros": budget.cost_limit_micros, "token_ceiling": budget.tokens,
            "estimated_cost_micros": estimated_cost, "results": results,
            "not_run": [check for check in _MODEL_PROBE_CHECKS if check not in seen]}


def run_search_probe(runs: RunService, actor: Actor, snapshot: Ref, budget: BudgetPolicy,
                     confirmed_free_calls: int | None, *, grant_id: str | None = None,
                     provider_no_overage: bool = False) -> dict:
    key = environ.get("DOUBAO_SEARCH_API_KEY")
    if not key:
        raise ValueError("DOUBAO_SEARCH_API_KEY is not configured in the local environment")
    if not confirmed_free_calls or confirmed_free_calls < 1:
        raise PermissionError("Doubao Search probe requires current verified free quota")
    if actor.project_id != "geo-case":
        raise PermissionError("External probe authorization is limited to project geo-case")
    provider = DoubaoSearchProvider(key)
    _consume_free_grant(runs, actor, "doubao_custom", grant_id, provider_no_overage)
    run = runs.create_run(actor, snapshot, replace(budget, cost_limit_micros=0))
    runs.admit_tasks(actor, run, ("search-probe",))
    request = AttemptRequest("search-probe", "search-probe", "doubao-public-search", "web_read")
    ticket = runs.reserve(actor, run, request)
    if not runs.authorize_attempt(actor, ticket):
        raise PermissionError("Search budget reservation is unavailable")
    start = monotonic()
    try:
        result = provider.probe(SYNTHETIC_PUBLIC_QUERY, timeout=ticket.timeout)
    finally:
        runs.settle(actor, ticket, Usage(0, 0, None, monotonic() - start))
    payload = asdict(result)
    raw = payload.pop("raw")
    ref = EvidenceStore(runs.store).put_raw(actor, RawDocument(raw, "application/json"))
    with runs.store.transaction() as con:
        con.execute("INSERT INTO search_receipts VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT DO NOTHING",
                    (actor.project_id, run.object_id, ref.object_id, result.provider, result.queried_at, SYNTHETIC_PUBLIC_QUERY))
    return {"run_id": run.object_id, "public_query": SYNTHETIC_PUBLIC_QUERY, "raw_result": asdict(ref), **payload}
