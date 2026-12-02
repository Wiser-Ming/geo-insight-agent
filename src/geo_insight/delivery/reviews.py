from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from hashlib import sha256
import json
from typing import Literal

from geo_insight.agent.events import append_event
from geo_insight.core.access import Actor, Ref, Role, require_project, require_role
from geo_insight.core.store import Store
from geo_insight.delivery.artifacts import artifact_row, draft_checksum, review_id
from geo_insight.evidence.lineage import LineageService


@dataclass(frozen=True)
class FactReview:
    fact_id: str
    evidence: Ref
    state: Literal["supported", "conflicting", "unknown"]
    reason: str


@dataclass(frozen=True)
class ReviewCommand:
    artifact: Ref
    review_id: str
    idempotency_key: str
    decision: Literal["approve", "changes_requested"]
    findings: tuple[FactReview, ...]
    reason: str
    reviewed_body_sha256: str | None = None
    all_material_claims_reviewed: bool = False


@dataclass(frozen=True)
class ReviewDecision:
    ref: Ref
    artifact: Ref
    state: str
    reviewer: str
    at: str


class ReviewService:
    def __init__(self, store: Store) -> None:
        self.store = store
        self.lineage = LineageService(store)

    def submit_review(self, actor: Actor, command: ReviewCommand) -> ReviewDecision:
        require_role(actor, Role.REVIEWER, Role.LEGAL_REVIEWER)
        require_project(actor, command.artifact.project_id)
        if command.decision == "approve":
            require_role(actor, Role.LEGAL_REVIEWER)
        if (command.decision not in {"approve", "changes_requested"} or not command.reason.strip()
            or not 0 < len(command.idempotency_key) <= 128 or command.review_id != review_id(command.artifact)):
            raise ValueError("Invalid command or pending review identity")
        content = {"command": asdict(command), "reviewer": actor.actor_id, "role": actor.role.value}
        canonical = json.dumps(content, ensure_ascii=False, sort_keys=True)
        digest = sha256(canonical.encode()).hexdigest()
        artifact = command.artifact
        with self.store.transaction() as con:
            prior = con.execute("SELECT request_digest, payload FROM artifact_reviews WHERE project_id=? AND request_key=?",
                                (actor.project_id, command.idempotency_key)).fetchone()
            if prior:
                if prior["request_digest"] != digest:
                    raise ValueError("Review idempotency key conflicts with the original request")
                recorded = json.loads(prior["payload"])["result"]
                return ReviewDecision(Ref(**recorded["ref"]), Ref(**recorded["artifact"]), recorded["state"],
                                      recorded["reviewer"], recorded["at"])
            row = artifact_row(con, artifact)
            latest = con.execute("SELECT MAX(revision) FROM artifact_revisions WHERE project_id=? AND artifact_id=?",
                                 (actor.project_id, artifact.object_id)).fetchone()[0]
            if row["state"] != "pending_review" or artifact.revision != latest:
                raise ValueError("Artifact is no longer the current pending review")
            version = json.loads(row["payload"])
            registered = {item["fact_id"]: Ref(**item["evidence"]) for item in version["request"]["facts"]}
            findings = {item.fact_id: item for item in command.findings}
            if len(findings) != len(command.findings) or any(
                key not in registered or item.evidence != registered[key] or not item.reason.strip()
                or item.state not in {"supported", "conflicting", "unknown"} for key, item in findings.items()
            ):
                raise ValueError("Review findings do not match the artifact fact and evidence bindings")
            if command.decision == "approve" and (findings.keys() != registered.keys()
                                                   or any(item.state != "supported" for item in findings.values())):
                raise ValueError("Approval requires explicit semantic support for each fact")
            if command.decision == "approve" and (not command.all_material_claims_reviewed
                                                   or command.reviewed_body_sha256 != draft_checksum(version)):
                raise ValueError("Approval requires attestation of the whole draft and its current checksum")
            state = "approved" if command.decision == "approve" else "changes_requested"
            ref = Ref(actor.project_id, "artifact_review", command.review_id, 1)
            result = ReviewDecision(ref, artifact, state, actor.actor_id, datetime.now(timezone.utc).isoformat())
            con.execute("INSERT INTO artifact_reviews VALUES (?, ?, ?, ?, ?)",
                        (actor.project_id, command.idempotency_key, ref.object_id, digest,
                         json.dumps({**content, "result": asdict(result)}, ensure_ascii=False, sort_keys=True)))
            self.lineage.add_edge(con, actor, ref, artifact, "derived_from")
            con.execute("UPDATE artifact_revisions SET state=? WHERE project_id=? AND artifact_id=? AND revision=?",
                        (state, actor.project_id, artifact.object_id, artifact.revision))
            diagnosis = version["request"]["diagnosis"]
            metric = con.execute("SELECT json_extract(payload, '$.metric_scope.object_id') FROM diagnoses WHERE project_id=? AND diagnosis_id=?",
                                 (actor.project_id, diagnosis["object_id"])).fetchone()
            if metric:
                runs = con.execute("SELECT run_id FROM runs WHERE project_id=? AND json_extract(snapshot, '$.kind')='metrics' AND json_extract(snapshot, '$.object_id')=?",
                                   (actor.project_id, metric[0])).fetchall()
                for run in runs:
                    append_event(con, Ref(actor.project_id, "run", run["run_id"], 1), "artifact_reviewed",
                                 {"revision": artifact.revision, "state": state})
        return result

    def invalidate_dependents(self, actor: Actor, changed: Ref) -> list[Ref]:
        require_role(actor, Role.OPERATOR, Role.REVIEWER, Role.LEGAL_REVIEWER)
        downstream = self.lineage.trace(actor, changed, "dependents").refs
        updated = []
        with self.store.transaction() as con:
            for ref in downstream:
                if ref.kind != "artifact":
                    continue
                cursor = con.execute("UPDATE artifact_revisions SET state='stale' WHERE project_id=? AND artifact_id=? AND revision=? AND state IN ('approved','pending_review')",
                                     (actor.project_id, ref.object_id, ref.revision))
                if cursor.rowcount:
                    updated.append(ref)
        return updated
