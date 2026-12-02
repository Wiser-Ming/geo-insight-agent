from dataclasses import asdict, replace
import json

import pytest

from geo_insight.casework.questions import Question, QuestionService, Q01_PROMPT, SamplingConditions
from geo_insight.core.access import Ref
from geo_insight.core.store import open_store
from test_bootstrap import implementation


def setup_budget(tmp_path):
    budget = implementation("agent.budgets")
    runs = implementation("agent.run_store")
    store = open_store(tmp_path / "db.sqlite3")
    actor = store.init_project("case")
    snapshot = QuestionService(store).freeze_questions(
        actor, [Question("Q01", Q01_PROMPT, "recommendation", "选择律所")],
        SamplingConditions("豆包", "快速", "Asia/Shanghai", 2),
    )
    return budget, runs.RunService(store), actor, snapshot


def test_all_global_limits_hold_across_versions(tmp_path):
    b, service, actor, snapshot = setup_budget(tmp_path)
    budget = b.BudgetPolicy()
    assert (budget.tasks, budget.tools, budget.tools_per_task, budget.replans, budget.tokens,
            budget.run_seconds, budget.task_seconds, budget.external_seconds, budget.content_revisions) == (10, 30, 6, 4, 40000, 720, 90, 15, 2)
    limits = replace(budget, tasks=2, tools=2, tools_per_task=1, replans=1, content_revisions=1)
    run = service.create_run(actor, snapshot, limits)
    service.admit_tasks(actor, run, ("first", "second"))
    service.admit_tasks(actor, run, ("second",))
    with pytest.raises(b.BudgetExceeded, match="tasks"):
        service.admit_tasks(actor, run, ("third",))
    request = b.AttemptRequest("a", "first", "metadata", "tool")
    ticket = service.reserve(actor, run, request)
    assert service.authorize_attempt(actor, ticket)
    assert not service.authorize_attempt(actor, ticket)
    service.settle(actor, ticket, b.Usage(0, 0, 0, 0.01))
    with pytest.raises(b.BudgetExceeded):
        service.reserve(actor, run, replace(request, action_id="b"))
    with pytest.raises(b.BudgetExceeded):
        service.reserve(actor, run, replace(request, action_id="c", task_id="second"))
    for kind in ("replan", "content_revision"):
        item = b.AttemptRequest(kind, "first", kind, kind)
        reserved = service.reserve(actor, run, item)
        assert service.authorize_attempt(actor, reserved)
        service.settle(actor, reserved, b.Usage(0, 0, 0, 0.01))
        with pytest.raises(b.BudgetExceeded):
            service.reserve(actor, run, replace(item, action_id=kind+"2"))


def test_spent_unknown_and_overestimate_do_not_reopen_budget(tmp_path):
    b, service, actor, snapshot = setup_budget(tmp_path)
    budget = replace(b.BudgetPolicy(), tokens=3)
    run = service.create_run(actor, snapshot, budget)
    service.admit_tasks(actor, run, ("t",))
    model = b.AttemptRequest("paid", "t", "model", "model", max_tokens=2, cost_micros=1, paid=True)
    with pytest.raises(b.BudgetExceeded, match="paid disabled"):
        service.reserve(actor, run, model)
    first = service.reserve(actor, run, replace(model, action_id="one", paid=False, cost_micros=0))
    assert service.authorize_attempt(actor, first)
    assert service.settle(actor, first, None).state == "unknown"
    with pytest.raises(b.BudgetExceeded, match="tokens"):
        service.reserve(actor, run, replace(model, action_id="two", paid=False, cost_micros=0))
    last = service.reserve(actor, run, replace(model, action_id="three", paid=False, max_tokens=1, cost_micros=0))
    assert service.authorize_attempt(actor, last)
    assert service.settle(actor, last, b.Usage(2, 1, 0, .1)).state == "overrun"
    with pytest.raises(b.BudgetExceeded, match="overrun"):
        service.reserve(actor, run, b.AttemptRequest("end", "t", "tool", "tool"))


def test_frozen_config_and_per_kind_deadlines_survive_resume_and_replan(tmp_path):
    b, service, actor, snapshot = setup_budget(tmp_path)
    policy = replace(b.BudgetPolicy(), model_seconds=8, web_seconds=11, tool_seconds=3)
    run = service.create_run(actor, snapshot, policy)
    service.admit_tasks(actor, run, ("t",))
    second_service = type(service)(service.store)
    original = second_service.policy(actor, run)
    assert original == policy
    newer = replace(policy, version="later", model_seconds=4)
    assert second_service.policy(actor, service.create_run(actor, snapshot, newer)) == newer
    assert [b.effective_timeout(original, kind, 30, 30) for kind in ("model","web_read","tool")] == [8,11,3]
    assert b.effective_timeout(original, "model", 1, 17) == 1
    ticket = second_service.reserve(actor, run, b.AttemptRequest("page", "t", "public_read", "web_read"))
    assert ticket.timeout == 11
    assert second_service.authorize_attempt(actor, ticket)
    second_service.settle(actor, ticket, b.Usage(0, 0, 0, 1))
    assert service.policy(actor, run) == original


def test_event_sequence_and_ledger_commit_together(tmp_path):
    b, service, actor, snapshot = setup_budget(tmp_path)
    run = service.create_run(actor, snapshot, b.BudgetPolicy())
    service.admit_tasks(actor, run, ("t",))
    attempt = service.reserve(actor, run, b.AttemptRequest("a","t","read","tool"))
    assert service.authorize_attempt(actor, attempt)
    service.settle(actor, attempt, b.Usage(0, 0, 0, .1))
    events = service.event_page(actor, run, after=0, limit=30)
    assert [event.sequence for event in events] == list(range(1, len(events)+1))
    assert events[-1].kind == "attempt_settled"
    with pytest.raises(PermissionError):
        service.event_page(replace(actor, project_id="other"), run, 0, 30)


def test_usage_summary_distinguishes_measured_reserved_and_unknown(tmp_path):
    b, service, actor, snapshot = setup_budget(tmp_path)
    run = service.create_run(actor, snapshot, b.BudgetPolicy(cost_limit_micros=100_000))
    service.admit_tasks(actor, run, ("research",))
    request = b.AttemptRequest("measured", "research", "model", "model",
                               max_tokens=1000, cost_micros=20_000, paid=True)
    measured = service.reserve(actor, run, request)
    assert service.authorize_attempt(actor, measured)
    service.settle(actor, measured, b.Usage(240, 130, 1500, .1))

    unknown = service.reserve(actor, run, replace(request, action_id="unknown", cost_micros=6000))
    assert service.authorize_attempt(actor, unknown)
    service.settle(actor, unknown, None)
    partial = service.reserve(actor, run, replace(request, action_id="partial", cost_micros=4000))
    assert service.authorize_attempt(actor, partial)
    service.settle(actor, partial, b.Usage(5, 7, None, .1))
    service.reserve(actor, run, replace(request, action_id="queued", cost_micros=5000))
    with pytest.raises(b.BudgetExceeded):
        service.reserve(actor, run, replace(request, action_id="denied", cost_micros=100_000))
    web = service.reserve(actor, run, b.AttemptRequest("browser", "research", "read", "web_read"))
    assert service.authorize_attempt(actor, web)
    service.settle(actor, web, b.Usage(0, 0, 0, .1))

    assert service.usage_summary(actor, run) == {
        "budget_limit_micros": 100_000, "input_tokens": 245, "output_tokens": 137,
        "estimated_spent_micros": 1500, "reserved_micros": 5000, "uncertain_micros": 10000,
        "state": "partial",
    }
    with pytest.raises(PermissionError):
        service.usage_summary(replace(actor, project_id="other"), run)


def test_usage_summary_preserves_historical_unknown_and_explicit_zero(tmp_path):
    b, service, actor, snapshot = setup_budget(tmp_path)
    history = service.create_run(actor, snapshot, b.BudgetPolicy())
    zero = service.create_run(actor, snapshot, b.BudgetPolicy(cost_limit_micros=0))
    assert service.usage_summary(actor, history)["estimated_spent_micros"] is None
    assert service.usage_summary(actor, history)["state"] == "unrecorded"
    assert service.usage_summary(actor, zero)["estimated_spent_micros"] == 0
    assert service.usage_summary(actor, zero)["input_tokens"] == 0


def test_usage_summary_keeps_missing_price_on_model_overrun(tmp_path):
    b, service, actor, snapshot = setup_budget(tmp_path)
    run = service.create_run(actor, snapshot, b.BudgetPolicy(cost_limit_micros=100_000))
    service.admit_tasks(actor, run, ("research",))
    ticket = service.reserve(actor, run, b.AttemptRequest(
        "overrun", "research", "model", "model", max_tokens=2, cost_micros=2000, paid=True,
    ))
    assert service.authorize_attempt(actor, ticket)
    assert service.settle(actor, ticket, b.Usage(2, 2, None, .1)).state == "overrun"
    usage = service.usage_summary(actor, run)
    assert usage["input_tokens"] == 2 and usage["output_tokens"] == 2
    assert usage["estimated_spent_micros"] is None
    assert usage["uncertain_micros"] == 2000 and usage["state"] == "partial"


def test_probe_cli_freezes_supplied_budget_file(tmp_path, capsys):
    b = implementation("agent.budgets")
    runs = implementation("agent.run_store")
    cli = implementation("cli")
    store = open_store(tmp_path / "business.sqlite3")
    actor = store.init_project("case")
    QuestionService(store).freeze_questions(actor, [Question("Q01", Q01_PROMPT, "recommendation", "选择律所")],
                                            SamplingConditions("豆包", "快速", "Asia/Shanghai", 2))
    configured = replace(b.BudgetPolicy(), version="local-v2", model_seconds=6)
    config = tmp_path / "budget.json"
    config.write_text(json.dumps(asdict(configured)), encoding="utf-8")
    assert cli.main(["model", "probe", "--project", "case", "--data-dir", str(tmp_path),
                     "--budget-config", str(config)]) == 0
    run_id = json.loads(capsys.readouterr().out)["run_id"]
    assert runs.RunService(store).policy(actor, Ref(actor.project_id, "run", run_id, 1)) == configured
