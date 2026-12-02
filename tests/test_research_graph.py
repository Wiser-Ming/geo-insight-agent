from dataclasses import asdict, replace

import pytest

from geo_insight.agent.tools import ToolGateway, ToolResult, ToolSpec, ToolCall
from test_bootstrap import implementation
from test_run_budget import setup_budget


def test_plan_depends_on_evidence_and_failure_replans(tmp_path):
    b, runs, actor, snapshot = setup_budget(tmp_path)
    rules = implementation("agent.gaps")
    planning = implementation("agent.plan")
    graph_module = implementation("agent.graph")
    checkpoints = implementation("worker.checkpoints")
    run = runs.create_run(actor, snapshot, b.BudgetPolicy())
    plan_service = planning.PlanService(runs)
    issued = []
    primary = lambda actor, payload, timeout: (issued.append("read"), ToolResult("failed", {}, (), "unavailable"))[1]
    fallback = lambda actor, payload, timeout: (issued.append("backup"), ToolResult("ok", {}, (snapshot,), None))[1]
    gateway = ToolGateway(
        [ToolSpec("read", {}, primary), ToolSpec("backup", {}, fallback)],
        plan_service.allowed, runs.authorize_attempt,
    )
    goal = rules.EvidenceRequirement("r1", ("read", "backup"), True)
    def planner(state, names, error):
        tool = "backup" if error else "read"
        return planning.PlanProposal((planning.ResearchTask(tool,"r1",(),(tool,),tool),))
    def choose(state, task, index):
        return ToolCall(f"step-{index}", task.task_id, task.tools[0], {})
    def verify(state, task, reply):
        return rules.EvidenceVerdict(task.requirement_id, reply.status == "ok",
            "fixture" if reply.status == "ok" else "unavailable",
            tuple(ref.object_id for ref in reply.evidence_refs), "observed")
    with checkpoints.open_checkpointer(tmp_path/"graph.sqlite3") as saver:
        graph = graph_module.build_graph(graph_module.AgentServices(
            runs, plan_service, gateway, planner, choose, verify
        ), saver)
        state = graph_module.start_state(actor, run, snapshot, [goal])
        result = graph.invoke(state, {"configurable":{"thread_id":run.object_id}})
        assert result["stop_reason"] == "satisfied"
        assert result["plan_version"] == 2
        assert issued == ["read","backup"]
        events = runs.event_page(actor, run, 0, 50)
        assert any(e.kind == "plan_revised" for e in events)
        supported = next(e for e in events if e.kind == "evidence_checked" and e.data["supported"])
        assert supported.data["evidence_refs"] == [asdict(snapshot)]
        assert supported.data["plan_version"] == 2
        assert graph.get_state({"configurable":{"thread_id":run.object_id}}).values["stop_reason"] == "satisfied"
        another = runs.create_run(actor,snapshot,b.BudgetPolicy())
        done = graph_module.start_state(actor, another, snapshot, [goal],
            [rules.EvidenceVerdict("r1", True, "verified", (snapshot.object_id,), "observed")])
        assert graph.invoke(done,{"configurable":{"thread_id":another.object_id}})["stop_reason"] == "satisfied"
        assert issued == ["read","backup"]


def test_replan_reuses_only_current_inputs(tmp_path):
    b, runs, actor, snapshot = setup_budget(tmp_path)
    rules = implementation("agent.gaps")
    planning = implementation("agent.plan")
    service = planning.PlanService(runs)
    run = runs.create_run(actor,snapshot,b.BudgetPolicy())
    requirements = [rules.EvidenceRequirement("gap",("lookup",),True)]
    same = planning.ResearchTask("logical","gap",(),("lookup",),"evidence-r1")
    v1 = service.revise_plan(actor,run,requirements,planning.PlanProposal((same,)),None,())
    identical = service.revise_plan(actor,run,requirements,planning.PlanProposal((same,)),v1,("logical",),"supplement")
    assert identical.reused == ("logical",)
    changed = service.revise_plan(actor,run,requirements,
        planning.PlanProposal((replace(same,input_signature="evidence-r2"),)),identical,("logical",),"new evidence")
    assert changed.reused == ()
    assert changed.version == 2
    with pytest.raises(ValueError,match="cycle"):
        service.revise_plan(actor,run,requirements,
            planning.PlanProposal((replace(same,depends_on=("logical",)),)),changed,(),"malformed")


def test_exhausted_graph_returns_verified_subset(tmp_path):
    b, runs, actor, snapshot = setup_budget(tmp_path)
    rules = implementation("agent.gaps")
    planning = implementation("agent.plan")
    graph_module = implementation("agent.graph")
    checkpoints = implementation("worker.checkpoints")
    run = runs.create_run(actor,snapshot,replace(b.BudgetPolicy(),tools=0))
    plans = planning.PlanService(runs)
    gateway = ToolGateway([], plans.allowed, runs.authorize_attempt)
    first = rules.EvidenceRequirement("done",(),True)
    remaining = rules.EvidenceRequirement("missing",("lookup",),True)
    services = graph_module.AgentServices(runs,plans,gateway,
        lambda *args: planning.PlanProposal((planning.ResearchTask("one","missing",(),("lookup",),"r1"),)),
        lambda state,task,n: ToolCall("attempt","one","lookup",{}),
        lambda *args: pytest.fail("an over-budget call must not verify evidence"))
    with checkpoints.open_checkpointer(tmp_path/"partial.sqlite3") as saver:
        state = graph_module.start_state(actor, run, snapshot, [first, remaining],
            [rules.EvidenceVerdict("done", True, "verified", (snapshot.object_id,), "observed")])
        final = graph_module.build_graph(services,saver).invoke(state,{"configurable":{"thread_id":run.object_id}})
    assert final["stop_reason"].startswith("budget")
    assert final["verdicts"][0]["supported"] is True
    assert final["gaps"][0]["requirement_id"] == "missing"


def test_evidence_verdict_requires_reference_and_expected_relation():
    rules = implementation("agent.gaps")
    requirement = rules.EvidenceRequirement("claim", ("lookup",), True, "official_support")
    unsupported = rules.EvidenceVerdict("claim", True, "assertion")
    assert rules.evaluate_gaps([requirement], [unsupported])
    referenced = replace(unsupported, evidence_ids=("known",), relation="official_support")
    assert rules.evaluate_gaps([requirement], [referenced], {"unrelated"})
    assert rules.evaluate_gaps([requirement], [replace(referenced, relation="mentioned")], {"known"})
    assert rules.evaluate_gaps([requirement], [referenced], {"known"}) == []


def test_model_reply_failure_stops_graph_with_partial_state(tmp_path):
    b, runs, actor, snapshot = setup_budget(tmp_path)
    rules = implementation("agent.gaps")
    planning = implementation("agent.plan")
    graph_module = implementation("agent.graph")
    run = runs.create_run(actor, snapshot, b.BudgetPolicy())
    plans = planning.PlanService(runs)
    gateway = ToolGateway([], plans.allowed, runs.authorize_attempt)

    def unavailable(*args):
        raise TimeoutError("provider diagnostic detail")

    services = graph_module.AgentServices(runs, plans, gateway, unavailable,
                                         lambda *args: pytest.fail("no tool was planned"),
                                         lambda *args: pytest.fail("no evidence was fetched"))
    state = graph_module.start_state(actor, run, snapshot, [rules.EvidenceRequirement("source", ("lookup",), True)])
    result = graph_module.build_graph(services, None).invoke(state)
    assert result["stop_reason"] == "model_unavailable"
    assert result["gaps"][0]["requirement_id"] == "source"
    assert any(e.kind == "research_stopped" for e in runs.event_page(actor, run, 0, 50))


def test_stale_plan_does_not_consume_task_budget(tmp_path):
    b, runs, actor, snapshot = setup_budget(tmp_path)
    rules = implementation("agent.gaps")
    planning = implementation("agent.plan")
    plans = planning.PlanService(runs)
    run = runs.create_run(actor, snapshot, replace(b.BudgetPolicy(), tasks=2))
    goal = [rules.EvidenceRequirement("gap", ("lookup",), True)]

    def proposal(task_id):
        return planning.PlanProposal((planning.ResearchTask(task_id, "gap", (), ("lookup",), task_id),))

    first = plans.revise_plan(actor, run, goal, proposal("active"), None)
    with pytest.raises(ValueError, match="conflict"):
        plans.revise_plan(actor, run, goal, proposal("stale"), None)
    second = plans.revise_plan(actor, run, goal, proposal("next"), first)
    assert second.version == 2


def test_graph_replays_committed_plan_and_completed_tool_without_calling_them_again(tmp_path):
    b, runs, actor, snapshot = setup_budget(tmp_path)
    gaps = implementation("agent.gaps")
    planning = implementation("agent.plan")
    g = implementation("agent.graph")
    plans = planning.PlanService(runs)
    run = runs.create_run(actor, snapshot, b.BudgetPolicy())
    requirement = gaps.EvidenceRequirement("source", ("lookup",), True)
    task = planning.ResearchTask("task", "source", (), ("lookup",), "local")
    plans.revise_plan(actor, run, [requirement], planning.PlanProposal((task,)), None)
    ticket = runs.reserve(actor, run, b.AttemptRequest("fixed", "task", "lookup", "tool"))
    assert runs.authorize_attempt(actor, ticket)
    runs.settle(actor, ticket, b.Usage(0, 0, 0, 0), tool_result=ToolResult("ok", {}, (snapshot,), None))
    gateway = ToolGateway([ToolSpec("lookup", {}, lambda *_: pytest.fail("tool should use the durable result"))],
                          plans.allowed, runs.authorize_attempt)
    services = g.AgentServices(runs, plans, gateway, lambda *_: pytest.fail("planner should restore its committed version"),
        lambda *_: ToolCall("fixed", "task", "lookup", {}),
        lambda state, task, result: gaps.EvidenceVerdict("source", result.status == "ok", "observed",
            tuple(ref.object_id for ref in result.evidence_refs), "observed"))
    state = g.start_state(actor, run, snapshot, [requirement])
    result = g.build_graph(services, None).invoke(state)
    repeat = g.build_graph(services, None).invoke(state)
    assert result["stop_reason"] == repeat["stop_reason"] == "satisfied"
    assert [event.kind for event in runs.event_page(actor, run, 0, 100)].count("evidence_checked") == 1
