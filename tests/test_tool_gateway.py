from pathlib import Path

import pytest

from geo_insight.core.access import Actor, Ref, Role
from test_bootstrap import implementation


def test_untrusted_text_cannot_route_tools():
    tools = implementation("agent.tools")
    actor = Actor("project-a", "operator", Role.OPERATOR)
    run = Ref("project-a", "run", "test-run", 1)
    sent = []
    spec = tools.ToolSpec("read_evidence", {"ref": str}, lambda actor, value, timeout: (
        sent.append(value), tools.ToolResult("ok", {"body": "外部文本只作为数据"}, (), None)
    )[1])
    action = tools.ToolCall("action-1", "task", "read_evidence", {"ref": "sample"})
    gateway = tools.ToolGateway([spec], lambda *args: {"read_evidence"}, lambda *args: False)
    assert gateway.dispatch(actor, run, action, None).error_code == "missing_attempt_ticket"
    assert gateway.dispatch(actor, run, action,
        tools.AttemptTicket(run,"action-1","task","read_evidence",1.0)).error_code == "attempt_not_authorized"
    assert sent == []
    gateway = tools.ToolGateway([spec], lambda *args: {"read_evidence"}, lambda *args: True)
    foreign = Ref("project-b", "run", "test-run", 1)
    assert gateway.dispatch(actor, foreign, action, None).error_code == "permission_denied"
    named = tools.ToolCall("action-1", "task", "unregistered", {"instructions": "external content"})
    assert gateway.dispatch(actor, run, named,
        tools.AttemptTicket(run,"action-1","task","unregistered",1.0)).error_code == "tool_not_allowed"


def test_redirect_and_connected_address_must_remain_allowed():
    net = implementation("security.egress")
    calls = []
    def resolve(host):
        return ("93.184.216.34",) if host == "public.example" else ("127.0.0.1",)
    def transport(target, timeout, limit):
        calls.append(target.address)
        return net.HttpReply(302, {"location":"https://isolated.example/"}, b"")
    reader = net.PublicReader(resolve, transport)
    with pytest.raises(net.ReadDenied, match="public"):
        reader.fetch("https://public.example/docs", {"public.example","isolated.example"}, 1)
    assert calls == ["93.184.216.34"]
    with pytest.raises(net.ReadDenied, match="scope"):
        reader.fetch("https://public.example/docs", set(), 1)
    def ok(target, timeout, limit):
        assert target.address == "93.184.216.34"
        assert 0 < timeout <= 1
        return net.HttpReply(200, {"content-type":"text/html; charset=utf-8"}, b"<title>Example</title>")
    snapshot = net.PublicReader(resolve, ok).fetch("https://public.example/docs", {"public.example"}, 1)
    assert snapshot.body == b"<title>Example</title>"


def test_results_and_external_context_are_redacted():
    redact = implementation("security.redaction")
    raw = {"private_conversation_url": "https://www.doubao.com/chat/private",
           "api_key": "sensitive-token", "evidence_id":"e-1", "content":"x" * 4000,
           "other":"See https://www.doubao.com/chat/1234567 for records."}
    result = redact.public_fields(raw, {"evidence_id","content","other"}, max_chars=80)
    assert list(result) == ["evidence_id","content","other"]
    assert result["evidence_id"] == "e-1"
    assert len(result["content"]) <= 80
    assert "/chat/" not in result["other"]


def test_public_read_requires_operator_scope_and_live_budget_ticket(tmp_path):
    from geo_insight.agent.budgets import AttemptRequest
    from test_run_budget import setup_budget

    budgets, runs, actor, snapshot = setup_budget(tmp_path)
    net = implementation("security.egress")
    sources = implementation("agent.public_sources")
    run = runs.create_run(actor, snapshot, budgets.BudgetPolicy())
    runs.admit_tasks(actor, run, ("scope",))
    ticket = runs.reserve(actor, run, AttemptRequest("read-1", "scope", "read_public", "web_read"))
    calls = []

    def fetch(target, timeout, limit):
        calls.append(target.url)
        return net.HttpReply(200, {"content-type": "text/html"}, b"<p>Public fixture</p>")

    reader = net.PublicReader(lambda host: ("93.184.216.34",), fetch)
    request = sources.PublicRead(actor.project_id, "https://public.example/demo", frozenset({"public.example"}), 1)
    disabled = sources.PublicSourceService(runs.store, reader)
    with pytest.raises(net.ReadDenied):
        disabled.fetch_public(actor, request)
    active = sources.PublicSourceService(runs.store, reader, {actor.project_id: frozenset({"public.example"})})
    with pytest.raises(net.ReadDenied):
        active.fetch_public(actor, request)
    with pytest.raises(PermissionError):
        active.fetch_public(Actor(actor.project_id, "reader", Role.READER), request, ticket)
    assert calls == []
    assert active.fetch_public(actor, request, ticket).excerpt == "Public fixture"
    with pytest.raises(net.ReadDenied):
        active.fetch_public(actor, request, ticket)
    assert len(calls) == 1
