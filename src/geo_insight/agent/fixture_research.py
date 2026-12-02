from pathlib import Path

from geo_insight.agent.budgets import BudgetPolicy
from geo_insight.agent.decision import ModelDecisionEngine
from geo_insight.agent.gaps import EvidenceRequirement, EvidenceVerdict
from geo_insight.agent.graph import AgentServices, build_graph, start_state
from geo_insight.agent.models import ModelReply, ModelService, ProviderGrant, ScriptedProvider, SuggestedTool, ToolOption
from geo_insight.agent.plan import PlanService
from geo_insight.agent.run_store import RunService
from geo_insight.agent.tools import ToolGateway, ToolResult, ToolSpec
from geo_insight.core.access import Actor, Ref
from geo_insight.core.store import Store
from geo_insight.worker.checkpoints import open_checkpointer


def run_fixture_research(store: Store, actor: Actor, snapshot: Ref, checkpoint_path: Path,
                         budget: BudgetPolicy) -> dict:
    fixture = "fixture"
    provider = ScriptedProvider([
        ModelReply(fixture, {"tasks": [{"task_id":"primary", "requirement_id":"source",
                                       "depends_on":[],"tools":["read_source"]}]}, (), 10, 8),
        ModelReply(fixture,None,(SuggestedTool("read_source",{}),),10,8),
        ModelReply(fixture, {"tasks": [{"task_id":"fallback", "requirement_id":"source",
                                       "depends_on":[],"tools":["find_alternative"]}]}, (),10,8),
        ModelReply(fixture,None,(SuggestedTool("find_alternative",{}),),10,8),
    ])
    runs = RunService(store)
    plans = PlanService(runs)
    engine = ModelDecisionEngine(ModelService(runs,provider,ProviderGrant()), fixture,
                                 (ToolOption("read_source",{},"Read fixed primary fixture"),
                                  ToolOption("find_alternative",{},"Look up fixed alternative fixture")))
    gateway = ToolGateway([
        ToolSpec("read_source", {}, lambda actor, params, timeout: ToolResult("failed",{},(),"source_unavailable")),
        ToolSpec("find_alternative", {}, lambda actor, params, timeout: ToolResult("ok", {"simulated": True}, (snapshot,), None)),
    ],plans.allowed,runs.authorize_attempt)
    def verifier(state, task, reply):
        return EvidenceVerdict(task.requirement_id, reply.status == "ok",
                               "fixture_only" if reply.status == "ok" else "source_unavailable",
                               tuple(ref.object_id for ref in reply.evidence_refs), "observed")
    run = runs.create_run(actor, snapshot, budget)
    services = AgentServices(runs, plans, gateway, engine.propose, engine.choose, verifier)
    gaps = [EvidenceRequirement("source",("read_source","find_alternative"),True)]
    with open_checkpointer(checkpoint_path, mutation_guard=store.transaction) as checkpointer:
        graph = build_graph(services,checkpointer)
        result = graph.invoke(start_state(actor,run,snapshot,gaps), {"configurable":{"thread_id":run.object_id}})
    return {"mode":"fixture", "run_id":run.object_id, "plan_version":result["plan_version"],
            "stop_reason":result["stop_reason"], "gaps":result["gaps"]}
