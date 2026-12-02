from dataclasses import asdict, dataclass
from hashlib import sha256
import json

from pydantic import BaseModel, ConfigDict, Field

from geo_insight.agent.models import ModelRequest, ModelService, ToolExchange, ToolOption
from geo_insight.agent.plan import PlanProposal, ResearchTask
from geo_insight.agent.state import ResearchState
from geo_insight.agent.tools import ToolCall
from geo_insight.core.access import Actor, Ref, Role


class ProposedTask(BaseModel):
    model_config = ConfigDict(extra="forbid")
    task_id: str
    requirement_id: str
    depends_on: list[str] = Field(default_factory=list)
    tools: list[str]


class ProposedPlan(BaseModel):
    model_config = ConfigDict(extra="forbid")
    tasks: list[ProposedTask]


@dataclass(frozen=True)
class ModelDecisionEngine:
    model: ModelService
    model_id: str
    tools: tuple[ToolOption, ...]

    def _run(self, state: ResearchState) -> tuple[Actor, Ref]:
        actor = state["actor"]
        return Actor(actor["project_id"], actor["actor_id"], Role(actor["role"])), Ref(**state["run"])

    def propose(self, state: ResearchState, gap_ids: tuple[str, ...], failure: str | None) -> PlanProposal:
        actor, run = self._run(state)
        self.model.runs.admit_tasks(actor, run, ("planning-control",))
        context = {
            "gaps": [gap for gap in state["gaps"] if gap["requirement_id"] in gap_ids],
            "previous": state["plan"], "failure_code": failure,
            "attempted": state.get("verdicts", [])[-6:],
        }
        text = ("Return a JSON research plan. Keep the scope of each gap. "
                "Do not invent evidence or use tools outside allowed_tools. "
                "Use a read tool to resolve an available gap. Use read_metrics for current_case_sources. "
                "Use check_documented_gaps only after other available reads fail. "
                "For an unresolved gap with no viable tool, omit the task.\n" + json.dumps(context, ensure_ascii=False))
        reply = self.model.call_model(actor, run, ModelRequest(
            f"plan-model-{state['plan_version'] + 1}", "planning-control", self.model_id,
            text, len(text.encode()) + 1400, 500, response_schema=ProposedPlan,
        ))
        proposal = ProposedPlan.model_validate(reply.structured, strict=True)
        tasks = []
        for item in proposal.tasks:
            if item.task_id == "planning-control" or item.requirement_id not in gap_ids:
                raise ValueError("Task does not target a current gap")
            signature = sha256(json.dumps(
                [state["input_snapshot"], item.requirement_id, sorted(item.tools), sorted(item.depends_on)],
                sort_keys=True,
            ).encode()).hexdigest()
            tasks.append(ResearchTask(item.task_id, item.requirement_id, tuple(item.depends_on),
                                      tuple(item.tools), signature))
        return PlanProposal(tuple(tasks))

    def choose(self, state: ResearchState, task: ResearchTask, attempt: int,
               *, history: tuple[ToolExchange, ...] = (), selected=None, scope: str = "") -> ToolCall:
        actor, run = self._run(state)
        tools = tuple(tool for tool in self.tools if tool.name in task.tools)
        if not tools:
            raise ValueError("No model tool matches the persisted task")
        context = {"task": asdict(task), "gaps": state["gaps"], "last_error_code": state["last_error"]}
        text = "Select one allowed tool for this evidence gap.\n" + json.dumps(context, ensure_ascii=False)
        reply = self.model.call_model(actor, run, ModelRequest(
            f"selector-{scope}{attempt}", task.task_id, self.model_id, text,
            len(text.encode()) + 1800 + sum(len(turn.result.encode()) + 250 for turn in history), 220,
            tool_options=tools, tool_history=history,
        ))
        first = reply.tool_calls[0]
        if selected is not None:
            selected(first)
        return ToolCall(f"research-{scope}{attempt}", task.task_id, first.name, first.arguments)
