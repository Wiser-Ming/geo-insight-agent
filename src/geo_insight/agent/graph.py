from collections.abc import Callable
from dataclasses import asdict, dataclass, replace
from time import monotonic

from langgraph.graph import END, START, StateGraph

from geo_insight.agent.budgets import AttemptRequest, BudgetExceeded, Usage
from geo_insight.agent.events import append_event
from geo_insight.agent.gaps import EvidenceRequirement, EvidenceVerdict, evaluate_gaps
from geo_insight.agent.plan import PlanProposal, PlanRevision, PlanService, ResearchTask, decode_task
from geo_insight.agent.run_store import RunService
from geo_insight.agent.state import ResearchState
from geo_insight.agent.tools import ToolCall, ToolGateway, ToolResult
from geo_insight.core.access import Actor, Ref, Role, require_project
from geo_insight.evidence.lineage import LineageService


@dataclass(frozen=True)
class AgentServices:
    runs: RunService
    plans: PlanService
    gateway: ToolGateway
    propose: Callable[[ResearchState, tuple[str, ...], str | None], PlanProposal]
    choose: Callable[[ResearchState, ResearchTask, int], ToolCall]
    verify: Callable[[ResearchState, ResearchTask, ToolResult], EvidenceVerdict]
    tool_kind: Callable[[str], str] = lambda name: "tool"


def start_state(actor: Actor, run: Ref, snapshot: Ref, requirements: list[EvidenceRequirement],
                evidence: list[EvidenceVerdict] | None = None, *, plan: PlanRevision | None = None,
                prior_plan: PlanRevision | None = None) -> ResearchState:
    require_project(actor, run.project_id)
    require_project(actor, snapshot.project_id)
    if len({item.requirement_id for item in requirements}) != len(requirements):
        raise ValueError("Evidence requirements need unique IDs")
    state: ResearchState = {
        "state_schema_rev": 1, "actor": {"project_id": actor.project_id, "actor_id": actor.actor_id, "role": actor.role.value}, "run": asdict(run), "input_snapshot": asdict(snapshot),
        "plan_version": 0, "plan": None, "requirements": [asdict(item) for item in requirements],
        "verdicts": [asdict(item) for item in (evidence or [])], "completed_tasks": [],
        "accepted_evidence_ids": [],
        "task_id": None, "attempt_no": 0, "last_error": None, "stop_reason": None,
    }
    if plan is not None:
        # The persisted plan is already bound to this input snapshot; replay its tasks idempotently.
        state["plan"] = asdict(plan)
        state["plan_version"] = plan.version
    if prior_plan is not None:
        # Continue the persisted version sequence, but require a fresh binding to this snapshot
        # before any tool runs: the next graph step must be `plan`, never `execute`.
        state["prior_plan"] = asdict(prior_plan)
        state["plan_version"] = prior_plan.version
    return state


def _identity(state: ResearchState) -> tuple[Actor, Ref]:
    data = state["actor"]
    return Actor(data["project_id"], data["actor_id"], Role(data["role"])), Ref(**state["run"])


def _plan_from_state(state: ResearchState) -> PlanRevision | None:
    data = state["plan"]
    if not data:
        return None
    return PlanRevision(data["version"], tuple(decode_task(task) for task in data["tasks"]),
                        tuple(data["reused"]), data["trigger"], data.get("scope"))


def _prior_plan_from_state(state: ResearchState) -> PlanRevision | None:
    data = state.get("prior_plan")
    if not data:
        return None
    return PlanRevision(data["version"], tuple(decode_task(task) for task in data["tasks"]),
                        tuple(data["reused"]), data["trigger"], data.get("scope"))


def build_graph(services: AgentServices, checkpointer):
    builder = StateGraph(ResearchState)
    lineage = LineageService(services.runs.store)

    def append(state, kind, fields):
        _, run = _identity(state)
        with services.runs.store.transaction() as con:
            append_event(con, run, kind, fields)

    def discover(state: ResearchState) -> dict:
        actor, run = _identity(state)
        snapshot = Ref(**state["input_snapshot"])
        if services.runs.research_snapshot(actor, run) != snapshot:
            raise ValueError("Research state does not match the frozen run input")
        requirements = [EvidenceRequirement(**item) for item in state["requirements"]]
        accepted = set(state.get("accepted_evidence_ids", ()))
        if state["attempt_no"] == 0 and state["verdicts"]:
            accepted.update(item.object_id for item in (snapshot, *lineage.trace(actor, snapshot, "sources").refs))
        gaps = evaluate_gaps(requirements, [EvidenceVerdict(**item) for item in state["verdicts"]], accepted)
        update = {"gaps": [asdict(gap) for gap in gaps], "accepted_evidence_ids": sorted(accepted)}
        if update["gaps"] != state.get("gaps"):
            append(state, "research_gaps", {"count": len(gaps)})
        if not any(gap.necessary for gap in gaps):
            update["stop_reason"] = "satisfied"
        return update

    def plan(state: ResearchState) -> dict:
        actor, run = _identity(state)
        previous = _plan_from_state(state) or _prior_plan_from_state(state)
        error = state["last_error"]
        durable = services.plans.current(actor, run)
        previous_version = previous.version if previous else 0
        if durable is not None and durable.version == previous_version + 1:
            return {"plan": asdict(durable), "plan_version": durable.version, "last_error": None,
                    "completed_tasks": list(durable.reused)}
        if durable is not None and durable.version > previous_version + 1:
            return {"stop_reason": "plan_checkpoint_mismatch"}
        try:
            replan_task = state["task_id"] or (previous.tasks[0].task_id if previous and previous.tasks else None)
            if previous and replan_task:
                scope = Ref(**state["input_snapshot"]).object_id[:12]
                attempt = AttemptRequest(f"replan-{scope}-{previous.version}", replan_task, "replan", "replan")
                ticket = services.runs.reserve(actor, run, attempt)
                if not services.runs.authorize_attempt(actor, ticket):
                    return {"stop_reason": "no_progress"}
                services.runs.settle(actor, ticket, Usage(0, 0, 0, 0))
            requested = tuple(item["requirement_id"] for item in state["gaps"])
            proposal = services.propose(state, requested, error)
            if not proposal.tasks:
                return {"stop_reason": "no_available_research_tasks"}
            active = services.plans.revise_plan(
                actor, run, [EvidenceRequirement(**item) for item in state["requirements"]],
                proposal, previous, tuple(state["completed_tasks"]), error,
                scope=Ref(**state["input_snapshot"]).object_id,
            )
        except BudgetExceeded as failure:
            return {"stop_reason": "budget:" + str(failure)}
        except (OSError, RuntimeError):
            return {"stop_reason": "model_unavailable"}
        except ValueError:
            return {"stop_reason": "invalid_plan"}
        if previous and active.version == previous.version:
            return {"stop_reason": "no_progress"}
        return {"plan": asdict(active), "plan_version": active.version, "last_error": None,
                "completed_tasks": list(active.reused)}

    def execute(state: ResearchState) -> dict:
        actor, run = _identity(state)
        active = _plan_from_state(state)
        done = set(state["completed_tasks"])
        gaps = {item["requirement_id"] for item in state["gaps"]}
        task = next((item for item in active.tasks if item.task_id not in done
                     and item.requirement_id in gaps and set(item.depends_on) <= done), None)
        if task is None:
            return {"stop_reason": "no_available_research_tasks"}
        number = state["attempt_no"] + 1
        try:
            call = services.choose(state, task, number)
            if call.task_id != task.task_id:
                return {"stop_reason": "unauthorized_task_selection"}
            ticket = services.runs.reserve(actor, run, AttemptRequest(
                call.action_id, task.task_id, call.tool_name, services.tool_kind(call.tool_name),
            ))
        except BudgetExceeded as failure:
            return {"stop_reason": "budget:" + str(failure)}
        except (OSError, RuntimeError):
            append(state, "model_unavailable", {"task_id": task.task_id, "plan_version": active.version})
            return {"task_id": task.task_id, "last_error": "model_unavailable", "attempt_no": number}
        except ValueError:
            return {"stop_reason": "invalid_tool_selection"}
        reply = services.runs.tool_result(actor, run, call.action_id)
        if reply is None:
            started = monotonic()
            reply = services.gateway.dispatch(actor, run, call, ticket)
            try:
                if reply.error_code not in {"attempt_not_authorized", "tool_not_allowed", "missing_attempt_ticket", "invalid_tool_arguments"}:
                    services.runs.settle(actor, ticket, Usage(0, 0, 0, monotonic() - started), tool_result=reply)
            except ValueError:
                # A permission decision before dispatch never starts its reservation.
                if reply.error_code != "permission_denied":
                    raise
        verdict = services.verify(state, task, reply)
        append(state, "research_tool_result",
               {"tool": call.tool_name, "state": reply.status, "evidence_count": len(reply.evidence_refs)})
        if verdict.requirement_id != task.requirement_id or (reply.status != "ok" and verdict.supported):
            raise ValueError("Evidence verifier contradicted its input scope")
        registered = {}
        for ref in reply.evidence_refs:
            try:
                lineage.trace(actor, ref, "sources")
            except LookupError:
                continue
            registered[ref.object_id] = ref
        requirement = EvidenceRequirement(**next(item for item in state["requirements"]
                                                 if item["requirement_id"] == task.requirement_id))
        if verdict.supported and evaluate_gaps([requirement], [verdict], set(registered)):
            verdict = replace(verdict, supported=False, reason="insufficient_evidence_binding", evidence_ids=())
        services.runs.record_evidence_check(actor, run, call.action_id, {"task_id": task.task_id, "supported": verdict.supported,
                                             "reason": verdict.reason, "action_id": call.action_id,
                                             "plan_version": active.version, "relation": verdict.relation,
                                             "evidence_refs": [asdict(registered[key]) for key in verdict.evidence_ids
                                                               if key in registered]})
        return {
            "task_id": task.task_id, "attempt_no": number,
            "verdicts": state["verdicts"] + [asdict(verdict)],
            "completed_tasks": list(done | {task.task_id}) if verdict.supported else list(done),
            "last_error": None if verdict.supported else (reply.error_code or verdict.reason),
            "accepted_evidence_ids": sorted(set(state.get("accepted_evidence_ids", ())) | set(registered)),
        }

    def route(state: ResearchState) -> str:
        if state["stop_reason"]:
            return "end"
        if not state["plan"] or state["last_error"]:
            return "plan"
        return "execute"

    def finish(state: ResearchState) -> dict:
        append(state, "research_stopped", {"reason": state["stop_reason"], "plan_version": state["plan_version"]})
        return {}

    builder.add_node("verify", discover)
    builder.add_node("plan", plan)
    builder.add_node("execute", execute)
    builder.add_node("finish", finish)
    builder.add_edge(START,"verify")
    builder.add_conditional_edges("verify", route, {"plan":"plan", "execute":"execute", "end":"finish"})
    builder.add_conditional_edges("plan", route, {"plan":"plan", "execute":"execute", "end":"finish"})
    builder.add_edge("execute","verify")
    builder.add_edge("finish",END)
    return builder.compile(checkpointer=checkpointer)
