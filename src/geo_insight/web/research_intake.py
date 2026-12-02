from dataclasses import asdict
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field

from geo_insight.agent.budgets import BudgetPolicy
from geo_insight.agent.events import append_event
from geo_insight.agent.run_store import RunService
from geo_insight.analytics.metrics import MetricService
from geo_insight.core.access import Actor, Ref, Role, require_role
from geo_insight.core.store import Store
from geo_insight.evidence.lineage import LineageService


class RefInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: str = Field(max_length=40)
    object_id: str = Field(max_length=128)
    revision: int = Field(default=1, ge=1)


class IntakeInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    text: str = Field(min_length=1, max_length=1000)
    snapshot: str = Field(min_length=1, max_length=128)
    run_id: str | None = Field(default=None, max_length=64)
    evidence: list[RefInput] = Field(default_factory=list, max_length=12)


class ConfirmInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    idempotency_key: str = Field(min_length=1, max_length=128)


def _classify(text: str) -> str:
    verbs = {"继续研究": "resume", "恢复研究": "resume", "补充证据": "supplement", "补证": "supplement",
             "诊断追问": "followup", "追问": "followup", "启动研究": "start", "开始研究": "start", "研究": "start"}
    value = text.strip().removeprefix("请").strip()
    return next((kind for verb, kind in verbs.items() if value.startswith(verb)), "clarify")


class ResearchIntake:
    def __init__(self, store: Store) -> None:
        self.store = store
        self.metrics = MetricService(store)
        self.runs = RunService(store)
        self.lineage = LineageService(store)

    def parse_research_intent(self, actor: Actor, value: IntakeInput) -> dict:
        require_role(actor, Role.OPERATOR)
        snapshot = Ref(actor.project_id, "metrics", value.snapshot, 1)
        metrics = self.metrics.read_snapshot(actor, snapshot)
        question_set = Ref(**metrics["scope"]["question_set"])
        kind = _classify(value.text)
        if kind == "clarify" or (kind in {"resume", "supplement"} and not value.run_id):
            return {"kind": "clarify", "options": ["启动研究", "诊断追问", "补充证据（需要运行 ID）", "继续研究（需要运行 ID）"]}
        run = Ref(actor.project_id, "run", value.run_id, 1) if value.run_id else None
        if run is not None:
            if kind not in {"resume", "supplement"} or self.runs.input_snapshot(actor, run) != snapshot:
                raise PermissionError("Research action must use its original metric snapshot and run")
        if value.evidence and kind != "supplement":
            raise ValueError("Evidence can only be submitted with a supplement command")
        if kind == "supplement" and not value.evidence:
            return {"kind": "clarify", "options": ["提供已有证据的版本引用"]}
        evidence = [Ref(actor.project_id, item.kind, item.object_id, item.revision) for item in value.evidence]
        if evidence:
            trace = self.lineage.trace(actor, snapshot, "sources")
            dependent = self.lineage.trace(actor, snapshot, "dependents")
            allowed = {snapshot, *trace.refs, *dependent.refs}
            for item in dependent.refs:
                if item.kind in {"diagnosis", "brand_candidate"}:
                    allowed.update(self.lineage.trace(actor, item, "sources").refs)
            if any(ref not in allowed for ref in evidence):
                raise PermissionError("Evidence is outside the frozen research scope")
        intent_id = uuid4().hex
        with self.store.transaction() as con:
            version = self._plan_version(con, run) if run else 0
            preview = {"intent_id": intent_id, "kind": kind, "question": value.text.strip(), "snapshot": asdict(snapshot),
                       "question_set": asdict(question_set), "run_id": value.run_id, "expected_plan_version": version,
                       "evidence": [asdict(item) for item in evidence], "scope": "local_case_evidence"}
            con.execute("INSERT INTO research_intents VALUES (?, ?, ?, ?, ?, NULL, NULL)",
                        (actor.project_id, intent_id, actor.actor_id, datetime.now(timezone.utc).isoformat(),
                         json.dumps(preview, ensure_ascii=False, sort_keys=True)))
        return preview

    def confirm(self, actor: Actor, intent_id: str, idempotency_key: str) -> dict:
        require_role(actor, Role.OPERATOR)
        if not idempotency_key.strip():
            raise ValueError("Research intent requires a nonempty idempotency key")
        current = datetime.now(timezone.utc)
        with self.store.transaction() as con:
            row = con.execute("SELECT * FROM research_intents WHERE project_id=? AND intent_id=? AND creator=?",
                              (actor.project_id, intent_id, actor.actor_id)).fetchone()
            if row is None:
                raise LookupError("Research intent is unavailable")
            used = con.execute("SELECT intent_id FROM research_intents WHERE project_id=? AND request_key=?",
                               (actor.project_id, idempotency_key)).fetchone()
            if row["request_key"] == idempotency_key:
                return json.loads(row["result"])
            if used or row["request_key"]:
                raise ValueError("Research intent idempotency key conflicts")
            if current - datetime.fromisoformat(row["created_at"]) > timedelta(minutes=15):
                raise ValueError("Research intent expired")
            preview = json.loads(row["payload"])
            snapshot = Ref(**preview["snapshot"])
            if preview["kind"] == "followup":
                result = self._followup(con, actor, snapshot)
            else:
                if preview["kind"] == "start":
                    run = Ref(actor.project_id, "run", uuid4().hex, 1)
                    policy = BudgetPolicy()
                    frozen = json.dumps(asdict(policy), sort_keys=True)
                    digest = sha256(frozen.encode()).hexdigest()
                    con.execute("INSERT INTO runs VALUES (?, ?, ?, ?, ?, 0)",
                                (actor.project_id, run.object_id, json.dumps(asdict(snapshot)), frozen, digest))
                    append_event(con, run, "run_started", {"policy_version": policy.version, "policy_digest": digest,
                                                           "mode": "local_case_evidence"})
                else:
                    run = Ref(actor.project_id, "run", preview["run_id"], 1)
                    active = self.runs._run(con, actor, run)
                    if (Ref(**json.loads(active["snapshot"])) != snapshot or active["overrun"]
                        or self._plan_version(con, run) != preview["expected_plan_version"]):
                        raise ValueError("Research scope, budget or plan changed after preview")
                    policy = self.runs._policy(active)
                con.execute("""INSERT INTO worker_queue (project_id, run_id, created_at, queued_generation) VALUES (?, ?, ?, 1)
                            ON CONFLICT DO UPDATE SET work_state='queued', queued_generation=queued_generation+1""",
                            (run.project_id, run.object_id, current.isoformat()))
                append_event(con, run, "research_intent_confirmed", {"kind": preview["kind"], "intent_id": intent_id,
                                                                      "evidence": preview["evidence"]})
                result = {"kind": preview["kind"], "run_id": run.object_id, "status": "queued",
                          "snapshot": asdict(snapshot), "policy_version": policy.version, "scope": preview["scope"]}
            con.execute("UPDATE research_intents SET request_key=?, result=? WHERE project_id=? AND intent_id=?",
                        (idempotency_key, json.dumps(result, ensure_ascii=False), actor.project_id, intent_id))
        return result

    def _followup(self, con, actor: Actor, snapshot: Ref) -> dict:
        related = self.lineage._trace(con, snapshot, "dependents").refs
        reports = []
        for ref in related:
            if ref.kind == "diagnosis":
                row = con.execute("SELECT payload FROM diagnoses WHERE project_id=? AND diagnosis_id=?",
                                  (actor.project_id, ref.object_id)).fetchone()
                saved = json.loads(row["payload"])
                reports.append({"ref": asdict(ref), "mode": saved["mode"], "claims": saved["claims"]})
        return {"kind": "followup", "status": "local_evidence_found" if reports else "evidence_gap",
                "diagnoses": reports, "snapshot": asdict(snapshot)}

    def _plan_version(self, con, run: Ref) -> int:
        return con.execute("SELECT COALESCE(MAX(version),0) FROM plan_versions WHERE project_id=? AND run_id=?",
                           (run.project_id, run.object_id)).fetchone()[0]
