from collections.abc import Callable
from dataclasses import asdict, dataclass
from hashlib import sha256
from html import unescape
import json
import re

from geo_insight.core.access import Actor, Ref, Role, require_project, require_role
from geo_insight.core.store import Store
from geo_insight.delivery.artifacts import artifact_row
from geo_insight.evidence.lineage import LineageService
from geo_insight.evidence.store import EvidenceStore


SEMANTIC_STATES = {"supported", "partial", "conflicting", "unrelated", "unknown"}
RULES = {
    "outcome_promise": r"保证.{0,12}(胜诉|结果|抚养权)|包赢|必赢|胜诉率|百分之百胜诉",
    "absolute_ranking": r"排名第一|全成都第一|最好律师|最权威|公认的.*专家",
    "unsupported_credentials": r"官方指定|司法机关推荐|法院推荐|首席.*专家|全国认证",
    "private_client_information": r"(?:身份证(?:号码)?|客户手机号)\s*[:：]?\s*\d{7,}",
    "third_party_endorsement": r"豆包官方推荐|权威机构推荐|第三方一致推荐|政府推荐",
}


@dataclass(frozen=True)
class ClaimInput:
    artifact: Ref
    claim_id: str
    statement: str
    artifact_anchor: str
    evidence: Ref
    evidence_anchor: str
    category: str


@dataclass(frozen=True)
class SemanticCheck:
    state: str
    reason: str
    assessor: str


@dataclass(frozen=True)
class ClaimVerdict:
    check_id: str
    claim_id: str
    structural_ok: bool
    semantic_state: str
    reason: str
    assessor: str
    evidence: Ref
    risk_codes: tuple[str, ...]
    research_gap: str | None
    owner_state: str = "pending"
    professional_state: str = "pending"


def compliance_signals(text: str) -> tuple[str, ...]:
    return tuple(name for name, pattern in RULES.items() if re.search(pattern, text))


class ClaimService:
    def __init__(self, store: Store) -> None:
        self.store = store
        self.lineage = LineageService(store)
        self.evidence = EvidenceStore(store)

    def verify_claim(self, actor: Actor, value: ClaimInput,
                     assessor: Callable[[ClaimInput], SemanticCheck] | None = None) -> ClaimVerdict:
        require_role(actor, Role.OPERATOR, Role.REVIEWER, Role.LEGAL_REVIEWER)
        require_project(actor, value.artifact.project_id)
        require_project(actor, value.evidence.project_id)
        if (not value.claim_id.strip() or not value.statement.strip() or not value.artifact_anchor.strip()
            or not value.evidence_anchor.strip() or value.category not in {"legal", "credential", "brand", "marketing", "observation"}):
            raise ValueError("A claim requires both anchors, an assertion and a supported category")
        with self.store.connection() as con:
            row = artifact_row(con, value.artifact)
            document = json.loads(row["payload"])
            registered = {Ref(**fact["evidence"]) for fact in document["request"]["facts"]}
            legal_registration = con.execute("""SELECT valid_from, valid_until FROM knowledge_snippets
                                                WHERE project_id=? AND domain='legal' AND json_extract(payload, '$.original.object_id')=?
                                                AND json_extract(payload, '$.source_role')='official_authority'
                                                AND valid_from<=date('now') AND (valid_until IS NULL OR valid_until>=date('now'))""",
                                             (actor.project_id, value.evidence.object_id)).fetchone()
        self.lineage.trace(actor, value.evidence, "sources")
        text = unescape(self.evidence.read_raw(actor, value.evidence).decode("utf-8", errors="replace"))
        artifact_fields = document["text"]
        searchable = "\n".join([artifact_fields["title"], artifact_fields["summary"], artifact_fields["body"],
                                 *[part for pair in artifact_fields["faq"] for part in pair]])
        valid = (value.evidence in registered and value.artifact_anchor in searchable and value.evidence_anchor in text)
        semantic = (assessor(value) if valid and assessor is not None else
                    SemanticCheck("unknown", "No valid, reviewed semantic assessment" if valid else "Anchor or evidence binding differs", "none"))
        if semantic.state not in SEMANTIC_STATES or not semantic.reason.strip() or not semantic.assessor.strip():
            raise ValueError("Invalid semantic verdict")
        risks = compliance_signals(value.statement)
        if value.category == "legal" and legal_registration is None:
            risks += ("authority_effective_version_unconfirmed",)
        gap = None if valid and semantic.state == "supported" and not risks else ("legal_authority" if value.category == "legal" else "source_quality")
        data = {"claim": asdict(value), "structural_ok": valid, "semantic_state": semantic.state, "reason": semantic.reason,
                "assessor": semantic.assessor, "evidence": asdict(value.evidence), "risk_codes": list(risks), "research_gap": gap}
        canonical = json.dumps(data, ensure_ascii=False, sort_keys=True)
        check_id = sha256(canonical.encode()).hexdigest()
        with self.store.transaction() as con:
            con.execute("INSERT INTO claim_checks VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT DO NOTHING",
                        (actor.project_id, value.artifact.object_id, value.artifact.revision, value.claim_id, check_id, canonical))
        return self._verdict(actor, value.artifact, check_id, data)

    def claims_for(self, actor: Actor, artifact: Ref) -> tuple[ClaimVerdict, ...]:
        require_project(actor, artifact.project_id)
        with self.store.connection() as con:
            artifact_row(con, artifact)
            rows = con.execute("""SELECT check_id, payload FROM claim_checks WHERE project_id=? AND artifact_id=?
                                AND artifact_revision=? ORDER BY rowid""", (actor.project_id, artifact.object_id, artifact.revision)).fetchall()
        return tuple(self._verdict(actor, artifact, row["check_id"], json.loads(row["payload"])) for row in rows)

    def record_owner_review(self, actor: Actor, artifact: Ref, decision: str, note: str) -> None:
        require_role(actor, Role.OPERATOR)
        require_project(actor, artifact.project_id)
        if decision not in {"accepted_for_research_demo", "changes_requested"} or not note.strip():
            raise ValueError("A research owner review requires a decision and reason")
        with self.store.transaction() as con:
            current = artifact_row(con, artifact)
            latest = con.execute("SELECT MAX(revision) FROM artifact_revisions WHERE project_id=? AND artifact_id=?",
                                 (actor.project_id, artifact.object_id)).fetchone()[0]
            if current["revision"] != latest or current["state"] == "stale":
                raise ValueError("Owner review requires the current artifact revision")
            prior = con.execute("""SELECT actor_id, decision, note FROM owner_reviews WHERE project_id=? AND artifact_id=?
                                AND artifact_revision=?""",
                                (actor.project_id, artifact.object_id, artifact.revision)).fetchone()
            if prior and (prior["actor_id"], prior["decision"], prior["note"]) != (actor.actor_id, decision, note):
                raise ValueError("Owner review already recorded a different decision for this revision")
            con.execute("INSERT INTO owner_reviews VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT DO NOTHING",
                        (actor.project_id, artifact.object_id, artifact.revision, actor.actor_id, decision, note))

    def _verdict(self, actor: Actor, artifact: Ref, key: str, data: dict) -> ClaimVerdict:
        with self.store.connection() as con:
            version = artifact_row(con, artifact)
            owner = con.execute("SELECT decision FROM owner_reviews WHERE project_id=? AND artifact_id=? AND artifact_revision=?",
                                (actor.project_id, artifact.object_id, artifact.revision)).fetchone()
        return ClaimVerdict(key, data["claim"]["claim_id"], data["structural_ok"], data["semantic_state"], data["reason"],
                            data["assessor"], Ref(**data["evidence"]), tuple(data["risk_codes"]), data["research_gap"],
                            owner["decision"] if owner else "pending", "approved" if version["state"] == "approved" else "pending")
