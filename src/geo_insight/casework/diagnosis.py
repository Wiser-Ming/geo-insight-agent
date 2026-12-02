from dataclasses import asdict, dataclass
from hashlib import sha256
import json
from typing import Literal

from geo_insight.analytics.metrics import MetricService
from geo_insight.core.access import Actor, Ref, Role, require_project, require_role
from geo_insight.core.store import Store
from geo_insight.evidence.lineage import LineageService


@dataclass(frozen=True)
class Claim:
    claim_id: str
    statement: str
    kind: Literal["observation", "gap", "hypothesis"]
    evidence_refs: tuple[Ref, ...]


@dataclass(frozen=True)
class ClaimVerdict:
    claim_id: str
    evidence_refs: tuple[Ref, ...]
    relevant_and_sufficient: bool
    reviewed_by: str
    reason: str


@dataclass(frozen=True)
class DiagnosisInput:
    metric_scope: Ref
    claims: tuple[Claim, ...]
    mode: Literal["brand","industry"]
    target: Ref | None = None
    comparison: Ref | None = None


class DiagnosisService:
    def __init__(self, store: Store) -> None:
        self.store = store
        self.lineage = LineageService(store)
        self.metrics = MetricService(store)

    def build_diagnosis(self, actor: Actor, request: DiagnosisInput, verdicts: list[ClaimVerdict]) -> Ref:
        require_role(actor, Role.OPERATOR, Role.REVIEWER)
        if request.mode not in {"industry","brand"} or (request.mode=="brand" and request.target is None):
            raise ValueError("Brand diagnosis requires a confirmed target")
        metric = self.metrics.read_snapshot(actor, request.metric_scope)
        comparison_status = "not_requested"
        if request.comparison is not None:
            other = self.metrics.read_snapshot(actor, request.comparison)
            comparison_status = ("comparable" if metric["scope"] == other["scope"]
                                 and metric["method_version"] == other["method_version"] else "not_comparable")
        reviews = {review.claim_id: review for review in verdicts}
        if len(reviews) != len(verdicts):
            raise ValueError("Diagnosis review contains duplicate verdicts")
        claims = []
        sources = {request.metric_scope}
        review_scope = {request.metric_scope, *self.lineage.trace(actor, request.metric_scope, "sources").refs}
        if request.comparison:
            sources.add(request.comparison)
            if comparison_status == "comparable":
                review_scope.update((request.comparison, *self.lineage.trace(actor, request.comparison, "sources").refs))
        with self.store.transaction() as con:
            if request.target:
                require_project(actor,request.target.project_id)
                target = con.execute("SELECT payload FROM brand_candidates WHERE project_id=? AND candidate_id=?",
                                    (actor.project_id,request.target.object_id)).fetchone()
                if request.target.kind != "brand_candidate" or request.target.revision != 1 or not target:
                    raise ValueError("Unrecognized target")
                recorded_target = json.loads(target["payload"])
                if recorded_target["website_scope_state"] != "verified":
                    raise ValueError("Brand target scope is not confirmed")
                if recorded_target.get("metric_scope") != asdict(request.metric_scope):
                    raise ValueError("Brand target was verified for another metric scope")
                sources.add(request.target)
                review_scope.update((request.target, *self.lineage.trace(actor, request.target, "sources").refs))
            ids = set()
            for claim in request.claims:
                if claim.claim_id in ids or not claim.statement.strip() or claim.kind not in {"observation","gap","hypothesis"}:
                    raise ValueError("Invalid or repeated diagnosis claim")
                ids.add(claim.claim_id)
                review = reviews.get(claim.claim_id)
                for ref in claim.evidence_refs:
                    require_project(actor,ref.project_id)
                sources.update(claim.evidence_refs)
                accepted = (
                    actor.role == Role.REVIEWER and review is not None and review.reviewed_by == actor.actor_id
                    and review.relevant_and_sufficient and review.reason.strip()
                    and claim.evidence_refs and set(claim.evidence_refs)==set(review.evidence_refs)
                    and set(claim.evidence_refs) <= review_scope
                )
                state = "hypothesis" if claim.kind=="hypothesis" else ("supported" if accepted else "pending_verification")
                claims.append({**asdict(claim),"state":state,
                               "review":asdict(review) if accepted and state=="supported" else None})
            body = {"mode":request.mode,"metric_scope":asdict(request.metric_scope),
                    "comparison_status":comparison_status,"claims":claims}
            canonical = json.dumps(body, ensure_ascii=False, sort_keys=True)
            key = sha256(json.dumps([canonical, asdict(request)],sort_keys=True,ensure_ascii=False).encode()).hexdigest()
            ref = Ref(actor.project_id,"diagnosis",key,1)
            added = con.execute("INSERT INTO diagnoses VALUES (?, ?, ?) ON CONFLICT DO NOTHING",
                                (actor.project_id,key,canonical))
            if added.rowcount:
                for dependency in sorted(sources,key=lambda item:(item.kind,item.object_id,item.revision)):
                    self.lineage.add_edge(con,actor,ref,dependency,"supported_by")
        return ref

    def read(self, actor: Actor, ref: Ref) -> dict:
        require_project(actor,ref.project_id)
        if ref.kind != "diagnosis" or ref.revision != 1:
            raise LookupError("Expected diagnosis reference")
        with self.store.connection() as con:
            row = con.execute("SELECT payload FROM diagnoses WHERE project_id=? AND diagnosis_id=?",
                              (actor.project_id,ref.object_id)).fetchone()
        if row is None:
            raise LookupError("Diagnosis was not found")
        return json.loads(row["payload"])
