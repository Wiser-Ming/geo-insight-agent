from dataclasses import asdict, dataclass
from hashlib import sha256
import json
from uuid import uuid4

from geo_insight.agent.budgets import AttemptRequest, BudgetExceeded, BudgetPolicy, Usage, effective_timeout
from geo_insight.agent.events import RunEvent, append_event
from geo_insight.agent.tools import AttemptTicket, ToolResult
from geo_insight.casework.questions import QuestionService
from geo_insight.core.access import Actor, Ref, Role, require_project, require_role
from geo_insight.core.store import Store


@dataclass(frozen=True)
class EffectRecord:
    action_id: str
    state: str
    measured: Usage | None


class RunService:
    def __init__(self, store: Store) -> None:
        self.store = store

    def create_run(self, actor: Actor, snapshot: Ref, policy: BudgetPolicy) -> Ref:
        require_role(actor, Role.OPERATOR)
        QuestionService(self.store).read(actor, snapshot)
        run = Ref(actor.project_id, "run", uuid4().hex, 1)
        with self.store.transaction() as con:
            self._insert_run(con, run, snapshot, policy)
        return run

    def _insert_run(self, con, run: Ref, snapshot: Ref, policy: BudgetPolicy) -> None:
        frozen = json.dumps(asdict(policy), sort_keys=True)
        digest = sha256(frozen.encode()).hexdigest()
        con.execute("INSERT INTO runs VALUES (?, ?, ?, ?, ?, 0)",
                    (run.project_id, run.object_id, json.dumps(asdict(snapshot)), frozen, digest))
        append_event(con, run, "run_started", {"policy_version": policy.version, "policy_digest": digest})

    def policy(self, actor: Actor, run: Ref) -> BudgetPolicy:
        with self.store.connection() as con:
            row = self._run(con, actor, run)
            return self._policy(row)

    def usage_summary(self, actor: Actor, run: Ref) -> dict:
        with self.store.connection() as con:
            limit = self._policy(self._run(con, actor, run)).cost_limit_micros
            rows = con.execute(
                """SELECT state, cost, result FROM run_attempts
                   WHERE project_id=? AND run_id=? AND state!='denied' AND (kind='model' OR cost>0)""",
                (actor.project_id, run.object_id),
            ).fetchall()

        results = [(row, Usage(**json.loads(row["result"])) if row["result"] else None) for row in rows]
        usage = [item for _, item in results if item is not None]
        priced = [item.cost_micros for item in usage if item.cost_micros is not None]
        reserved = [row["cost"] for row in rows if row["state"] in {"reserved", "started"}]
        uncertain = [row["cost"] for row, item in results
                     if row["state"] == "unknown" or (item is not None and item.cost_micros is None)]
        known_zero = not rows and limit == 0
        state = "partial" if reserved or uncertain else "known" if usage or known_zero else "unrecorded"
        return {
            "budget_limit_micros": limit,
            "input_tokens": sum(item.input_tokens for item in usage) if usage or known_zero else None,
            "output_tokens": sum(item.output_tokens for item in usage) if usage or known_zero else None,
            "estimated_spent_micros": sum(priced) if priced or known_zero else None,
            "reserved_micros": sum(reserved),
            "uncertain_micros": sum(uncertain),
            "state": state,
        }

    def extend_research_capacity(self, actor: Actor, run: Ref, policy: BudgetPolicy, authorization: str) -> None:
        """Explicit operator continuation: retain monetary ceiling, snapshot and every attempt."""
        require_role(actor, Role.OPERATOR)
        if not authorization.strip() or len(authorization) > 240:
            raise ValueError('An explicit user continuation reference is required')
        with self.store.transaction() as con:
            row = self._run(con, actor, run)
            previous = self._policy(row)
            if policy.cost_limit_micros != previous.cost_limit_micros or policy.version != previous.version:
                raise ValueError('Capacity continuation cannot change the monetary ceiling or policy family')
            if any(getattr(policy, key) < value for key, value in asdict(previous).items()
                   if key not in {'version', 'cost_limit_micros'}):
                raise ValueError('Capacity continuation must preserve existing limits')
            if row['overrun'] or con.execute("SELECT 1 FROM run_attempts WHERE project_id=? AND run_id=? AND state IN ('started','reserved') LIMIT 1",
                                             (actor.project_id, run.object_id)).fetchone():
                raise ValueError('Finish active effects before authorizing more research capacity')
            frozen = json.dumps(asdict(policy), sort_keys=True)
            digest = sha256(frozen.encode()).hexdigest()
            if digest == row['policy_digest']:
                return
            append_event(con, run, 'research_capacity_authorized', {'authorization': authorization,
                'actor': actor.actor_id, 'previous_policy': asdict(previous), 'previous_digest': row['policy_digest'],
                'policy': asdict(policy), 'policy_digest': digest})
            con.execute('UPDATE runs SET policy=?,policy_digest=? WHERE project_id=? AND run_id=?',
                        (frozen, digest, actor.project_id, run.object_id))

    def retry_identity(self, actor: Actor, run: Ref, action: str) -> str:
        with self.store.connection() as con:
            current = self._run(con, actor, run)
            row = self._attempt(con, run, action)
            if not row or row['state'] != 'denied' or row['detail'] not in {
                    'tools exhausted', 'tools per task exhausted', 'tokens exhausted', 'time exhausted', 'tasks'}:
                return action
            changed = con.execute("SELECT 1 FROM run_events WHERE project_id=? AND run_id=? AND kind='research_capacity_authorized' LIMIT 1",
                                  (actor.project_id, run.object_id)).fetchone()
            return action[:105] + '-cap-' + current['policy_digest'][:12] if changed else action

    def input_snapshot(self, actor: Actor, run: Ref) -> Ref:
        with self.store.connection() as con:
            return Ref(**json.loads(self._run(con, actor, run)["snapshot"]))

    def research_snapshot(self, actor: Actor, run: Ref) -> Ref:
        with self.store.connection() as con:
            frozen = Ref(**json.loads(self._run(con, actor, run)["snapshot"]))
            downstream = con.execute("SELECT metric_id FROM collection_research WHERE project_id=? AND run_id=?",
                                     (actor.project_id, run.object_id)).fetchone()
        return Ref(actor.project_id, "metrics", downstream["metric_id"], 1) if downstream else frozen

    def admit_tasks(self, actor: Actor, run: Ref, task_ids: tuple[str, ...]) -> None:
        require_role(actor, Role.OPERATOR)
        with self.store.transaction() as con:
            self._admit_tasks(con, actor, run, task_ids)

    def _admit_tasks(self, con, actor: Actor, run: Ref, task_ids: tuple[str, ...]) -> None:
        if any(not isinstance(item, str) or not item or len(item) > 128 for item in task_ids):
            raise ValueError("Invalid logical task ID")
        policy = self._policy(self._run(con, actor, run))
        admitted = {row["task_id"] for row in con.execute(
            "SELECT task_id FROM run_tasks WHERE project_id=? AND run_id=?", (actor.project_id, run.object_id))}
        new = set(task_ids) - admitted
        if len(new) + len(admitted) > policy.tasks:
            raise BudgetExceeded("tasks")
        for key in sorted(new):
            con.execute("INSERT INTO run_tasks VALUES (?, ?, ?)", (actor.project_id, run.object_id, key))
            append_event(con, run, "task_admitted", {"task_id": key})

    def reserve(self, actor: Actor, run: Ref, attempt: AttemptRequest) -> AttemptTicket:
        require_role(actor, Role.OPERATOR)
        serialized = json.dumps(asdict(attempt), sort_keys=True)
        denied = None
        with self.store.transaction() as con:
            row = self._run(con, actor, run)
            policy = self._policy(row)
            known = self._attempt(con, run, attempt.action_id)
            if known:
                if known["payload"] != serialized:
                    raise ValueError("Stable attempt identity has conflicting inputs")
                if known["state"] == "denied":
                    raise BudgetExceeded(known["detail"])
                return AttemptTicket(run, attempt.action_id, attempt.task_id, attempt.operation, known["timeout"])
            if con.execute("SELECT 1 FROM run_tasks WHERE project_id=? AND run_id=? AND task_id=?",
                           (actor.project_id, run.object_id, attempt.task_id)).fetchone() is None:
                raise ValueError("Attempt must refer to an admitted logical task")
            prior = con.execute("SELECT * FROM run_attempts WHERE project_id=? AND run_id=?",
                                (actor.project_id, run.object_id)).fetchall()
            timeout = effective_timeout(
                policy, attempt.kind, policy.run_seconds - sum(item["seconds"] for item in prior),
                policy.task_seconds - sum(item["seconds"] for item in prior if item["task_id"] == attempt.task_id),
            )
            denied = self._constraint(row, policy, prior, attempt, timeout)
            if denied:
                con.execute("INSERT INTO run_attempts VALUES (?, ?, ?, ?, ?, ?, 'denied', 0, 0, 0, 0, ?, NULL)",
                            (actor.project_id, run.object_id, attempt.action_id, attempt.task_id, attempt.kind, serialized, denied))
                append_event(con, run, "attempt_denied", {"action_id": attempt.action_id, "reason": denied})
            else:
                con.execute("INSERT INTO run_attempts VALUES (?, ?, ?, ?, ?, ?, 'reserved', ?, ?, ?, ?, NULL, NULL)",
                            (actor.project_id, run.object_id, attempt.action_id, attempt.task_id, attempt.kind,
                             serialized, timeout, timeout, attempt.max_tokens, attempt.cost_micros or 0))
                append_event(con, run, "attempt_reserved", {"action_id": attempt.action_id, "kind": attempt.kind})
        if denied:
            raise BudgetExceeded(denied)
        return AttemptTicket(run, attempt.action_id, attempt.task_id, attempt.operation, timeout)

    def authorize_attempt(self, actor: Actor, ticket: AttemptTicket, *, kind: str | None = None, on_start=None) -> bool:
        require_role(actor, Role.OPERATOR)
        with self.store.transaction() as con:
            run = self._run(con, actor, ticket.run)
            row = self._attempt(con, ticket.run, ticket.action_id)
            if run["overrun"] or row is None or row["state"] != "reserved" or not self._matches(row, ticket):
                return False
            if kind is not None and row["kind"] != kind:
                return False
            con.execute("UPDATE run_attempts SET state='started' WHERE project_id=? AND run_id=? AND action_id=?",
                        (actor.project_id, ticket.run.object_id, ticket.action_id))
            if on_start is not None:
                on_start(con)
            append_event(con, ticket.run, "attempt_started", {"action_id": ticket.action_id})
            return True

    def settle(self, actor: Actor, ticket: AttemptTicket, measured: Usage | None, *,
               tool_result: ToolResult | None = None) -> EffectRecord:
        require_role(actor, Role.OPERATOR)
        with self.store.transaction() as con:
            self._run(con, actor, ticket.run)
            row = self._attempt(con, ticket.run, ticket.action_id)
            if row is None or not self._matches(row, ticket) or row["state"] in {"reserved", "denied"}:
                raise ValueError("Attempt was not started by the ledger")
            result = None
            if tool_result is not None:
                if row["kind"] not in {"tool", "web_read"}:
                    raise ValueError("Only tool attempts accept durable tool results")
                for ref in tool_result.evidence_refs:
                    require_project(actor, ref.project_id)
                result = json.dumps(asdict(tool_result), ensure_ascii=False, sort_keys=True)
                if len(result.encode()) > 256 * 1024:
                    raise ValueError("Tool result exceeds recovery size limit")
            if row["state"] != "started":
                previous = Usage(**json.loads(row["result"])) if row["result"] else None
                if previous != measured:
                    raise ValueError("Conflicting duplicate usage settlement")
                if result is not None:
                    prior = self._stored_tool_result(con, ticket.run, ticket.action_id)
                    if prior is None or prior["payload"] != result:
                        raise ValueError("Conflicting duplicate tool result")
                return EffectRecord(ticket.action_id, row["state"], previous)
            state = "settled"
            tokens, cost, elapsed = row["tokens"], row["cost"], row["seconds"]
            if measured is None:
                state = "unknown"
            else:
                tokens = measured.input_tokens + measured.output_tokens
                cost = row["cost"] if measured.cost_micros is None else measured.cost_micros
                elapsed = measured.seconds
                if measured.cost_micros is None:
                    state = "unknown"
                if tokens > row["tokens"] or cost > row["cost"] or elapsed > row["timeout"]:
                    state = "overrun"
                    con.execute("UPDATE runs SET overrun=1 WHERE project_id=? AND run_id=?",
                                (actor.project_id, ticket.run.object_id))
            con.execute("""UPDATE run_attempts SET state=?, tokens=?, cost=?, seconds=?, result=?
                           WHERE project_id=? AND run_id=? AND action_id=?""",
                        (state, tokens, cost, elapsed, None if measured is None else json.dumps(asdict(measured)),
                         actor.project_id, ticket.run.object_id, ticket.action_id))
            if result is not None:
                con.execute("INSERT INTO research_tool_results (project_id, run_id, action_id, payload) VALUES (?, ?, ?, ?)",
                            (actor.project_id, ticket.run.object_id, ticket.action_id, result))
            append_event(con, ticket.run, "attempt_settled", {"action_id": ticket.action_id, "state": state})
        return EffectRecord(ticket.action_id, state, measured)

    def tool_result(self, actor: Actor, run: Ref, action_id: str) -> ToolResult | None:
        with self.store.connection() as con:
            self._run(con, actor, run)
            row = self._stored_tool_result(con, run, action_id)
        if row is None:
            return None
        payload = json.loads(row["payload"])
        return ToolResult(payload["status"], payload["data"], tuple(Ref(**item) for item in payload["evidence_refs"]),
                          payload["error_code"])

    def record_evidence_check(self, actor: Actor, run: Ref, action_id: str, fields: dict) -> None:
        require_role(actor, Role.OPERATOR)
        with self.store.transaction() as con:
            self._run(con, actor, run)
            result = self._stored_tool_result(con, run, action_id)
            if result and result["checked"]:
                return
            append_event(con, run, "evidence_checked", fields)
            if result is not None:
                con.execute("UPDATE research_tool_results SET checked=1 WHERE project_id=? AND run_id=? AND action_id=?",
                            (run.project_id, run.object_id, action_id))

    def _stored_tool_result(self, con, run: Ref, action_id: str):
        return con.execute("SELECT payload, checked FROM research_tool_results WHERE project_id=? AND run_id=? AND action_id=?",
                           (run.project_id, run.object_id, action_id)).fetchone()

    def event_page(self, actor: Actor, run: Ref, after: int, limit: int) -> list[RunEvent]:
        if after < 0 or not 1 <= limit <= 250:
            raise ValueError("Invalid event cursor or page size")
        with self.store.connection() as con:
            self._run(con, actor, run)
            rows = con.execute("""SELECT seq, kind, at, data FROM run_events
                WHERE project_id=? AND run_id=? AND seq>? ORDER BY seq LIMIT ?""",
                (actor.project_id, run.object_id, after, limit)).fetchall()
        return [RunEvent(row["seq"], row["kind"], row["at"], json.loads(row["data"])) for row in rows]

    def _run(self, con, actor: Actor, run: Ref):
        require_project(actor, run.project_id)
        if run.kind != "run" or run.revision != 1:
            raise LookupError("Run reference required")
        row = con.execute("SELECT * FROM runs WHERE project_id=? AND run_id=?",
                          (actor.project_id, run.object_id)).fetchone()
        if row is None:
            raise LookupError("Run does not exist")
        return row

    def _policy(self, row) -> BudgetPolicy:
        if sha256(row["policy"].encode()).hexdigest() != row["policy_digest"]:
            raise ValueError("Frozen run budget hash mismatch")
        return BudgetPolicy(**json.loads(row["policy"]))

    def _attempt(self, con, run: Ref, key: str):
        return con.execute("SELECT * FROM run_attempts WHERE project_id=? AND run_id=? AND action_id=?",
                           (run.project_id, run.object_id, key)).fetchone()

    def _matches(self, row, ticket: AttemptTicket) -> bool:
        return (row["task_id"] == ticket.task_id and row["timeout"] == ticket.timeout
                and json.loads(row["payload"])["operation"] == ticket.operation)

    def _constraint(self, run, policy: BudgetPolicy, prior, request: AttemptRequest, timeout: float) -> str | None:
        group = {"tool", "web_read"}
        if run["overrun"]:
            return "overrun frozen"
        if not timeout:
            return "time exhausted"
        if request.paid and policy.cost_limit_micros is None:
            return "paid disabled"
        if request.cost_micros is None:
            return "cost cannot be reserved"
        if request.cost_micros and (policy.cost_limit_micros is None or
            sum(row["cost"] for row in prior) + request.cost_micros > policy.cost_limit_micros):
            return "cost exhausted"
        if sum(row["tokens"] for row in prior) + request.max_tokens > policy.tokens:
            return "tokens exhausted"
        if request.kind in group:
            if sum(row["kind"] in group for row in prior) >= policy.tools:
                return "tools exhausted"
            if sum(row["kind"] in group and row["task_id"] == request.task_id for row in prior) >= policy.tools_per_task:
                return "tools per task exhausted"
        if request.kind == "replan" and sum(row["kind"] == "replan" for row in prior) >= policy.replans:
            return "replans exhausted"
        if request.kind == "content_revision" and sum(row["kind"] == "content_revision" for row in prior) >= policy.content_revisions:
            return "content revisions exhausted"
        return None
