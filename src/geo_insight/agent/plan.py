from dataclasses import asdict, dataclass
import json

from geo_insight.agent.events import append_event
from geo_insight.agent.gaps import EvidenceRequirement
from geo_insight.agent.run_store import RunService
from geo_insight.core.access import Actor, Ref, Role, require_project, require_role


@dataclass(frozen=True)
class ResearchTask:
    task_id: str
    requirement_id: str
    depends_on: tuple[str, ...]
    tools: tuple[str, ...]
    input_signature: str


@dataclass(frozen=True)
class PlanProposal:
    tasks: tuple[ResearchTask, ...]


@dataclass(frozen=True)
class PlanRevision:
    version: int
    tasks: tuple[ResearchTask, ...]
    reused: tuple[str, ...]
    trigger: str | None = None
    scope: str | None = None


def decode_task(payload: dict) -> ResearchTask:
    return ResearchTask(payload["task_id"], payload["requirement_id"], tuple(payload["depends_on"]),
                        tuple(payload["tools"]), payload["input_signature"])


def _validate(requirements: list[EvidenceRequirement], proposal: PlanProposal) -> None:
    scope = {requirement.requirement_id: set(requirement.allowed_tools) for requirement in requirements}
    tasks = {task.task_id: task for task in proposal.tasks}
    if len(tasks) != len(proposal.tasks):
        raise ValueError("Research tasks need unique logical IDs")
    signatures = set()
    for task in proposal.tasks:
        if not task.task_id or not task.input_signature or not task.tools or len(set(task.tools)) != len(task.tools):
            raise ValueError("Research task lacks its logical input or allowed tools")
        if task.requirement_id not in scope or not set(task.tools) <= scope[task.requirement_id]:
            raise ValueError("Proposed tools exceed requirement scope")
        if not set(task.depends_on) <= tasks.keys():
            raise ValueError("Unknown task dependency")
        signature = (task.requirement_id, task.input_signature, tuple(sorted(task.tools)))
        if signature in signatures:
            raise ValueError("Repeated equivalent research task")
        signatures.add(signature)
    resolved = set()
    while len(resolved) < len(tasks):
        added = {key for key, task in tasks.items() if key not in resolved and set(task.depends_on) <= resolved}
        if not added:
            raise ValueError("Research task dependency cycle")
        resolved.update(added)


def _reusable(previous: PlanRevision | None, proposal: PlanProposal, completed: tuple[str, ...]) -> tuple[str, ...]:
    if previous is None:
        return ()
    old = {task.task_id: task for task in previous.tasks if task.task_id in completed}
    reusable = set()
    while True:
        added = {task.task_id for task in proposal.tasks
                 if old.get(task.task_id) == task and set(task.depends_on) <= reusable} - reusable
        if not added:
            return tuple(sorted(reusable))
        reusable.update(added)


class PlanService:
    def __init__(self, runs: RunService) -> None:
        self.runs = runs

    def revise_plan(self, actor: Actor, run: Ref, requirements: list[EvidenceRequirement],
                    proposal: PlanProposal, previous: PlanRevision | None, completed: tuple[str, ...] = (),
                    trigger: str | None = None, scope: str | None = None) -> PlanRevision:
        require_role(actor, Role.OPERATOR)
        require_project(actor, run.project_id)
        _validate(requirements, proposal)
        reused = _reusable(previous, proposal, completed)
        with self.runs.store.transaction() as con:
            persisted = self._load(con, run)
            if (persisted.version if persisted else 0) != (previous.version if previous else 0):
                raise ValueError("Plan revision conflict")
            if persisted and persisted.tasks != previous.tasks:
                raise ValueError("Plan revision conflict")
            if previous and previous.tasks == proposal.tasks:
                return PlanRevision(previous.version, previous.tasks, reused, previous.trigger, previous.scope)
            self.runs._admit_tasks(con, actor, run, tuple(task.task_id for task in proposal.tasks))
            next_version = 1 if previous is None else previous.version + 1
            result = PlanRevision(next_version, proposal.tasks, reused, trigger, scope)
            con.execute("INSERT INTO plan_versions VALUES (?, ?, ?, ?)",
                        (run.project_id, run.object_id, next_version, json.dumps(asdict(result))))
            append_event(con, run, "plan_created" if previous is None else "plan_revised",
                         {"version": next_version, "reused": list(reused), "trigger": trigger})
        return result

    def allowed(self, actor: Actor, run: Ref, task_id: str) -> set[str]:
        require_project(actor, run.project_id)
        with self.runs.store.connection() as con:
            active = self._load(con, run)
        if active is None:
            return set()
        return next((set(task.tools) for task in active.tasks if task.task_id == task_id), set())

    def current(self, actor: Actor, run: Ref) -> PlanRevision | None:
        require_project(actor, run.project_id)
        with self.runs.store.connection() as con:
            self.runs._run(con, actor, run)
            return self._load(con, run)

    def _load(self, con, run: Ref) -> PlanRevision | None:
        row = con.execute("""SELECT payload FROM plan_versions WHERE project_id=? AND run_id=?
                           ORDER BY version DESC LIMIT 1""", (run.project_id, run.object_id)).fetchone()
        if row is None:
            return None
        parsed = json.loads(row["payload"])
        return PlanRevision(parsed["version"], tuple(decode_task(task) for task in parsed["tasks"]),
                            tuple(parsed["reused"]), parsed["trigger"], parsed.get("scope"))
