from dataclasses import replace
from hashlib import sha256

import pytest
import json
from pydantic import BaseModel, ConfigDict

from test_bootstrap import implementation
from test_run_budget import setup_budget


class Result(BaseModel):
    model_config = ConfigDict(extra="forbid")
    goal: str
    evidence_ids: list[str]


def model_context(tmp_path, *, timeout=7):
    definition = implementation("agent.models")
    b, service, actor, snapshot = setup_budget(tmp_path)
    run = service.create_run(actor, snapshot, replace(b.BudgetPolicy(), model_seconds=timeout))
    service.admit_tasks(actor, run, ("plan",))
    return definition, service, actor, run


def test_model_structured_output_and_tool_call_validation(tmp_path):
    definition, service, actor, run = model_context(tmp_path)
    scripted = definition.ScriptedProvider([
        definition.ModelReply("fixture", {"goal":"verify","evidence_ids":["source-1"]}, (), 2, 3),
        definition.ModelReply("fixture", {"goal":"verify","evidence_ids":["fake"]}, (), 2, 3),
        definition.ModelReply("fixture", None, (definition.SuggestedTool("outside_scope", {}),), 2, 3),
    ])
    command = definition.ModelRequest(
        "first","plan","fixture","plan JSON",100,64, response_schema=Result,
        allowed_evidence_ids=frozenset({"source-1"}),
    )
    invoke = definition.ModelService(service, scripted, definition.ProviderGrant())
    assert invoke.call_model(actor, run, command).structured["goal"] == "verify"
    with pytest.raises(ValueError, match="evidence"):
        invoke.call_model(actor, run, replace(command, action_id="second"))
    schema = definition.ToolOption("lookup", {"query":str}, "Read public source index")
    with pytest.raises(ValueError, match="tool"):
        invoke.call_model(actor, run, replace(command, action_id="third", response_schema=None, tool_options=(schema,)))


def test_model_probe_is_offline_without_authorization(tmp_path):
    definition, service, actor, run = model_context(tmp_path)
    request = definition.ModelRequest("a","plan","network","auth probe JSON",100,64,response_schema=Result)
    class GuardedProvider:
        is_external=True
        def invoke(self,*args,**kwargs):
            raise AssertionError("network must not be called")
    with pytest.raises(PermissionError):
        definition.ModelService(service,GuardedProvider(),definition.ProviderGrant()).call_model(actor,run,request)
    with pytest.raises(PermissionError):
        definition.ModelService(service,GuardedProvider(),
            definition.ProviderGrant(external_allowed=True)).call_model(actor,run,replace(request,contains_private=True))


def test_provider_uses_frozen_model_deadline_not_current_defaults(tmp_path):
    definition, service, actor, run = model_context(tmp_path)
    fake = definition.ScriptedProvider([definition.ModelReply("fixture", {"goal":"ok","evidence_ids":[]}, (), 3, 4)])
    request = definition.ModelRequest("a","plan","fixture","probe JSON",80,32,response_schema=Result)
    result = definition.ModelService(service,fake,definition.ProviderGrant()).call_model(actor,run,request)
    assert result.input_tokens == 3
    assert fake.timeouts == [7]
    with pytest.raises(RuntimeError, match="already consumed"):
        definition.ModelService(service,fake,definition.ProviderGrant()).call_model(actor,run,request)


def test_external_probe_accepts_only_preapproved_text(tmp_path):
    definition, service, actor, run = model_context(tmp_path)
    request = definition.ModelRequest("probe", "plan", "network", "Fixed synthetic text", 80, 32,
                                      response_schema=Result)
    fake = definition.ScriptedProvider([definition.ModelReply("network", {"goal": "ok", "evidence_ids": []}, (), 3, 4)])
    fake.is_external = True
    grant = definition.ProviderGrant(external_allowed=True, model="network", input_micros_per_million=0,
                                     output_micros_per_million=0,
                                     approved_probe_hashes=frozenset({sha256(request.text.encode()).hexdigest()}))
    invoke = definition.ModelService(service, fake, grant)
    with pytest.raises(PermissionError, match="scope"):
        invoke.call_model(actor, run, replace(request, text="Unreviewed raw observation"))
    assert fake.timeouts == []
    assert invoke.call_model(actor, run, request).structured["goal"] == "ok"


def test_deepseek_flash_uses_official_endpoint_and_native_thinking_switch(monkeypatch):
    definition = implementation("agent.models")
    providers = implementation("agent.providers")
    seen = []

    class Response:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def read(self, size):
            return json.dumps({"model": "deepseek-flash", "choices": [{"message": {
                "content": '{"goal":"verify","evidence_ids":[]}'}}],
                "usage": {"prompt_tokens": 5, "completion_tokens": 3}}).encode()

    class Opener:
        def open(self, request, timeout):
            seen.append((request.full_url, json.loads(request.data), timeout))
            return Response()

    monkeypatch.setattr(providers, "build_opener", lambda *args: Opener())
    provider = providers.DeepSeekProvider("test-placeholder")
    request = definition.ModelRequest("a", "plan", "deepseek-flash", "Return JSON", 64, 32, response_schema=Result)
    reply = provider.invoke(request, timeout=2)
    endpoint, payload, timeout = seen[0]
    assert endpoint == "https://api.deepseek.com/chat/completions"
    assert payload["thinking"] == {"type": "disabled"}
    assert "enable_thinking" not in payload and "enable_search" not in payload
    assert timeout == 2 and reply.structured["goal"] == "verify" and reply.input_tokens == 5


def test_incomplete_model_response_keeps_usage_but_cannot_pass_schema(tmp_path, monkeypatch):
    definition, runs, actor, run = model_context(tmp_path)
    providers = implementation("agent.providers")
    payload = {"model": "deepseek-flash", "choices": [{"finish_reason": "length", "message": {
        "content": '{"goal":"verify","evidence_ids":[]}',
    }}], "usage": {"prompt_tokens": 14, "completion_tokens": 5}}

    class Response:
        def __enter__(self): return self
        def __exit__(self, *args): return False
        def read(self, size): return json.dumps(payload).encode()

    class Opener:
        def open(self, request, timeout): return Response()

    monkeypatch.setattr(providers, "build_opener", lambda *args: Opener())
    request = definition.ModelRequest("truncated", "plan", "deepseek-flash", "Return JSON", 128, 32, response_schema=Result)
    grant = definition.ProviderGrant(external_allowed=True, model=request.model, input_micros_per_million=0,
                                     output_micros_per_million=0, approved_probe_hashes=frozenset({definition.probe_payload_digest(request)}))
    service = definition.ModelService(runs, providers.DeepSeekProvider("placeholder"), grant)
    with pytest.raises(ValueError, match="completion"):
        service.call_model(actor, run, request)
    with runs.store.connection() as con:
        row = runs._attempt(con, run, "truncated")
    assert row["state"] == "settled" and row["tokens"] == 19


def test_dashscope_probe_requires_verified_zero_cost_configuration(tmp_path, monkeypatch, capsys):
    import geo_insight.cli as cli

    store = implementation("core.store").open_store(tmp_path / "business.sqlite3")
    store.init_project("case")
    monkeypatch.setenv("DASHSCOPE_API_KEY", "fixture-value")
    request = ["model", "probe", "--project", "case", "--data-dir", str(tmp_path), "--provider", "dashscope"]
    with pytest.raises(SystemExit):
        cli.main(request)
    assert "verified free-only quota" in capsys.readouterr().err


def test_tool_result_roundtrip_uses_native_message_and_frozen_payload(monkeypatch, tmp_path):
    m, runs, actor, run = model_context(tmp_path)
    providers = implementation("agent.providers")
    sent = []

    class Response:
        def __enter__(self): return self
        def __exit__(self, *args): return False
        def read(self, size):
            return json.dumps({"model": "deepseek-flash", "choices": [{"message": {"content": "ready"}}],
                               "usage": {"prompt_tokens": 8, "completion_tokens": 2}}).encode()

    class Opener:
        def open(self, request, timeout):
            sent.append(json.loads(request.data))
            return Response()

    monkeypatch.setattr(providers, "build_opener", lambda *args: Opener())
    turn = m.ToolExchange(m.SuggestedTool("lookup", {"query": "sample"}, "call_abc"), '{"status":"unavailable"}')
    request = m.ModelRequest("turn", "plan", "deepseek-flash", "Follow up", 128, 32, plain_text=True, tool_history=(turn,))
    grant = m.ProviderGrant(external_allowed=True, model=request.model, input_micros_per_million=0,
                            output_micros_per_million=0, approved_probe_hashes=frozenset({m.probe_payload_digest(request)}))
    service = m.ModelService(runs, providers.DeepSeekProvider("placeholder"), grant)
    with pytest.raises(PermissionError):
        service.call_model(actor, run, replace(request, tool_history=(replace(turn, result='{"status":"different"}'),)))
    assert sent == []
    result = service.call_model(actor, run, request)
    assert result.text == "ready"
    assert [row["role"] for row in sent[0]["messages"]] == ["user", "assistant", "tool"]
    assert sent[0]["messages"][-1]["tool_call_id"] == "call_abc"
def test_free_probe_claim_is_fail_closed_and_consumed_once(tmp_path):
    from geo_insight.agent.probes import _consume_free_grant
    from geo_insight.agent.run_store import RunService
    from geo_insight.core.store import open_store

    store = open_store(tmp_path / "business.sqlite3")
    actor = store.init_project("geo-case")
    runs = RunService(store)
    with pytest.raises(PermissionError, match="free-only"):
        _consume_free_grant(runs, actor, "test", "trial-g4-grant", False)
    _consume_free_grant(runs, actor, "test", "trial-g4-grant", True)
    with pytest.raises(PermissionError, match="already used"):
        _consume_free_grant(runs, actor, "test", "trial-g4-grant", True)


@pytest.mark.parametrize("missing_usage", [False, True])
def test_deepseek_probe_requires_budget_and_records_bounded_calls(tmp_path, monkeypatch, missing_usage):
    from geo_insight.agent import probes, providers
    from geo_insight.agent.budgets import BudgetPolicy
    from geo_insight.agent.run_store import RunService
    from geo_insight.casework.questions import Q01_PROMPT, Question, QuestionService, SamplingConditions
    from geo_insight.core.store import open_store

    store = open_store(tmp_path / "business.sqlite3")
    actor = store.init_project("geo-case")
    snapshot = QuestionService(store).freeze_questions(actor, [Question("Q01", Q01_PROMPT, "recommendation", "选择律所")],
                                                       SamplingConditions("豆包", "快速", "Asia/Shanghai", 2))
    runs = RunService(store)
    sent = []
    replies = [{"content": "GEO_READY"}, {"content": '{"goal":"verify","evidence_ids":[]}'}]
    for index, name in enumerate(("lookup_fixture", "fallback_catalog", "verify_scope")):
        replies.append({"tool_calls": [{"id": f"call_{index}", "function": {
            "name": name, "arguments": '{"query":"synthetic example"}',
        }}]})
    replies.append({"content": '{"goal":"verify","evidence_ids":["synthetic-scope-ok"]}'})

    class Response:
        def __enter__(self): return self
        def __exit__(self, *args): return False
        def read(self, size):
            usage = {} if missing_usage and len(sent) == 2 else {"prompt_tokens": 14, "completion_tokens": 5}
            return json.dumps({"model": "deepseek-flash", "choices": [{"message": replies[len(sent) - 1]}],
                               "usage": usage}).encode()

    class Opener:
        def open(self, request, timeout):
            sent.append(json.loads(request.data))
            return Response()

    monkeypatch.setenv("DEEPSEEK_API_KEY", "synthetic-test-key")
    monkeypatch.setattr(providers, "build_opener", lambda *args: Opener())

    def probe(**options):
        return probes.run_model_probe(runs, actor, snapshot, BudgetPolicy(), "deepseek", grant_id="synthetic-approval", **options)

    with pytest.raises(PermissionError, match="approved budget"):
        probe()
    with pytest.raises(PermissionError, match="approved budget"):
        probe(approved_cost_micros=1)
    assert sent == []
    output = probe(approved_cost_micros=40000)
    assert output["mode"] == "live_synthetic_probe" and output["cost_ceiling_micros"] == 30720
    assert output["token_ceiling"] == 13056
    assert sent[1]["response_format"] == {"type": "json_object"}
    if missing_usage:
        assert len(output["results"]) == len(sent) == 2
        assert output["estimated_cost_micros"] is None
        assert output["results"][-1]["ledger_state"] == "unknown" and not output["results"][-1]["passed"]
        assert output["not_run"][0] == "probe-native-tool"
    else:
        assert output["estimated_cost_micros"] == 6 * (14 * 2 + 5 * 8)
        assert len(output["results"]) == len(sent) == 6 and all(row["passed"] for row in output["results"])
        assert output["not_run"] == []
        assert len(sent[2]["tools"]) == 3
        assert [row["tool_call_id"] for row in sent[-1]["messages"] if row["role"] == "tool"] == ["call_0", "call_1", "call_2"]
    calls_used = len(sent)
    with pytest.raises(PermissionError, match="already used"):
        probe(approved_cost_micros=40000)
    assert len(sent) == calls_used
