from dataclasses import asdict, dataclass
from datetime import datetime, timezone
import json
import re
from typing import Literal

from geo_insight.analytics.ranking import owned_rank, rank_anchors
from geo_insight.analytics.entities import brand_key, check_entity_key, firm_key, normalized_name
from geo_insight.analytics.reasons import AnchoredReason, bind_reason
from geo_insight.core.access import Actor, Ref, Role, require_project, require_role
from geo_insight.core.store import Store
from geo_insight.evidence.lineage import LineageService
from geo_insight.observations.imports import ObservationService, ReferenceView


Stance = Literal["mention", "recommended", "negated"]


@dataclass(frozen=True)
class MentionCandidate:
    name: str
    kind: Literal["firm", "lawyer", "brand"]
    quote: str
    stance: Stance
    rank: int | None = None
    rank_quote: str | None = None
    entity_key: str | None = None
    affiliation: str | None = None
    start: int | None = None
    reason: str | None = None
    reason_start: int | None = None
    reason_reference_ordinals: tuple[int, ...] = ()


@dataclass(frozen=True)
class ExtractionCandidate:
    mentions: tuple[MentionCandidate, ...]
    coverage: Literal["partial", "complete"] = "complete"


@dataclass(frozen=True)
class ExtractionReview:
    action: Literal["approve", "return"]
    note: str
    corrected: ExtractionCandidate | None = None


@dataclass(frozen=True)
class EntityMatch:
    name: str
    kind: str
    quote: str
    start: int
    end: int
    stance: Stance
    rank: int | None
    rank_quote: str | None
    entity_key: str | None
    affiliation: str | None
    affiliation_verified: bool = False
    reason: str | None = None
    reason_claim: AnchoredReason | None = None


@dataclass(frozen=True)
class ExtractionRevision:
    ref: Ref
    observation: Ref
    state: str
    coverage: str
    entity_matches: tuple[EntityMatch, ...]
    recorded_by: str
    recorded_at: str
    review_note: str | None
    reason_reference_revision: int | None = None


def _match(answer: str, mention: MentionCandidate, references: ReferenceView,
           *, reviewed: bool, anchors: list[tuple[str, int, int]]) -> EntityMatch:
    if mention.kind not in {"firm", "lawyer", "brand"} or mention.stance not in {"mention", "recommended", "negated"}:
        raise ValueError("Unknown entity kind or stance")
    if not mention.name.strip() or not mention.quote.strip():
        raise ValueError("Entity names and quotes are required")
    start = answer.find(mention.quote) if mention.start is None else mention.start
    if start < 0 or not answer.startswith(mention.quote, start):
        raise ValueError("Entity span does not match the original answer")
    if mention.start is None and answer.find(mention.quote, start + 1) >= 0:
        raise ValueError("Repeated original quote requires explicit position")
    if normalized_name(mention.name) not in normalized_name(mention.quote):
        raise ValueError("Entity name must appear in the original quote")
    stance = mention.stance
    if re.search(rf"(?:不推荐|不建议选择|不建议委托)\s*{re.escape(mention.name)}", mention.quote):
        stance = "negated"
    rank = None
    if (
        stance == "recommended" and type(mention.rank) is int and mention.rank > 0
        and mention.rank_quote and mention.name in mention.rank_quote
        and mention.rank_quote in answer
        and not re.search("不分先后|不属于官方排名|不是官方排名|无排名", answer)
    ):
        rank_at = answer.find(mention.rank_quote, start)
        named_at = rank_at + mention.rank_quote.index(mention.name)
        name_in_quote = mention.quote.find(mention.name)
        if rank_at >= start and name_in_quote >= 0 and named_at == start + name_in_quote:
            result = owned_rank(answer, mention.name, named_at, mention.kind, anchors, prefix_start=rank_at)
            if result and result[0] == mention.rank and result[1] <= rank_at + len(mention.rank_quote):
                rank = mention.rank
    key = mention.entity_key
    if key is not None:
        check_entity_key(key, mention.kind)
    if mention.kind == "lawyer" and not reviewed:
        key = None
    if mention.kind == "firm" and key is None:
        key = firm_key(mention.name)
    if mention.kind == "brand" and key is None:
        key = brand_key(mention.name)
    reason_claim = None
    if mention.reason:
        reason_text = normalized_name(re.sub(r"[\*_`]", "", mention.reason.lstrip(" -")))
        confirmed_ordinals = {
            entry.get("panel_ordinal") for entry in references.inline
            if reason_text in normalized_name(re.sub(r"[\*_`]", "", str(entry.get("answer_section", ""))))
        }
        if not set(mention.reason_reference_ordinals) <= confirmed_ordinals:
            raise ValueError("Reason reference lacks an observed link to the anchored text")
        reason_claim = bind_reason(answer, mention.name, mention.reason,
                                   tuple(mention.reason_reference_ordinals), start=mention.reason_start)
    elif mention.reason_reference_ordinals:
        raise ValueError("A reference must attach to an anchored reason")
    return EntityMatch(
        mention.name, mention.kind, mention.quote, start, start + len(mention.quote), stance,
        rank, mention.rank_quote if rank is not None else None, key, mention.affiliation,
        False, mention.reason, reason_claim,
    )


class ExtractionService:
    def __init__(self, store: Store) -> None:
        self.store = store
        self.observations = ObservationService(store)
        self.lineage = LineageService(store)

    def stage_extraction(self, actor: Actor, observation: Ref, candidate: ExtractionCandidate) -> Ref:
        require_role(actor, Role.OPERATOR, Role.REVIEWER)
        base = self.observations.read(actor, observation)
        if base.status != "complete":
            raise ValueError("Only complete answers can be extracted")
        payload = self._payload(base.answer, candidate, self.observations.effective_reference_view(actor, observation), reviewed=False)
        with self.store.transaction() as con:
            latest = self._latest(con, actor, observation.object_id)
            if latest and latest["state"] in {"pending_review", "approved"} and latest["payload"] == payload:
                ref = self._ref(actor, observation.object_id, latest["revision"])
                self.lineage.add_edge(con, actor, ref, observation, "derived_from")
                return ref
            revision = 1 if latest is None else latest["revision"] + 1
            return self._insert(con, actor, observation.object_id, revision, "pending_review", payload, None)

    def review_extraction(self, actor: Actor, draft: Ref, review: ExtractionReview) -> Ref:
        require_role(actor, Role.REVIEWER)
        original = self.read(actor, draft)
        if review.action not in {"approve", "return"} or not review.note.strip():
            raise ValueError("A review disposition and reason are required")
        payload = None
        if review.corrected is not None:
            answer = self.observations.read(actor, original.observation).answer
            payload = self._payload(answer, review.corrected, self.observations.effective_reference_view(actor, original.observation),
                                    reviewed=review.action == "approve")
        with self.store.transaction() as con:
            current = self._latest(con, actor, draft.object_id)
            if current is None or current["revision"] != draft.revision or current["state"] != "pending_review":
                raise ValueError("Cannot review a stale or closed extraction")
            payload = current["payload"] if payload is None else payload
            data = json.loads(payload)
            if review.action == "approve" and any(
                match["entity_key"] is None for match in data["matches"]
            ):
                raise ValueError("Unresolved entities need human disambiguation")
            state = "approved" if review.action == "approve" else "returned"
            return self._insert(con, actor, draft.object_id, draft.revision + 1, state, payload, review.note)

    def read(self, actor: Actor, ref: Ref) -> ExtractionRevision:
        require_project(actor, ref.project_id)
        if ref.kind != "extraction":
            raise LookupError("Expected extraction reference")
        with self.store.connection() as con:
            row = con.execute(
                "SELECT * FROM extraction_revisions WHERE project_id=? AND observation_id=? AND revision=?",
                (actor.project_id, ref.object_id, ref.revision),
            ).fetchone()
        if row is None:
            raise LookupError("Extraction revision does not exist")
        payload = json.loads(row["payload"])
        return ExtractionRevision(
            ref, Ref(actor.project_id, "observation", ref.object_id, 1), row["state"], payload["coverage"],
            tuple(self._decode_match(match) for match in payload["matches"]), row["recorded_by"],
            row["recorded_at"], row["review_note"], payload.get("reason_reference_revision"),
        )

    def current(self, actor: Actor, observation: Ref) -> ExtractionRevision | None:
        require_project(actor, observation.project_id)
        if observation.kind != "observation" or observation.revision != 1:
            raise LookupError("Expected observation reference")
        with self.store.connection() as con:
            latest = self._latest(con, actor, observation.object_id)
        return None if latest is None else self.read(actor, self._ref(actor, observation.object_id, latest["revision"]))

    def _decode_match(self, data: dict) -> EntityMatch:
        fields = dict(data)
        claim = fields.get("reason_claim")
        if claim is not None:
            claim["reference_ordinals"] = tuple(claim["reference_ordinals"])
            fields["reason_claim"] = AnchoredReason(**claim)
        return EntityMatch(**fields)

    def _payload(self, answer: str, candidate: ExtractionCandidate, references: ReferenceView,
                 *, reviewed: bool) -> str:
        if candidate.coverage not in {"partial", "complete"} or len(candidate.mentions) > 200:
            raise ValueError("Invalid extraction scope")
        anchors = rank_anchors(answer, candidate.mentions)
        matches = [_match(answer, mention, references, reviewed=reviewed, anchors=anchors)
                   for mention in candidate.mentions]
        reference_version = references.revision if any(
            item.reason_claim and item.reason_claim.reference_ordinals for item in matches
        ) else None
        return json.dumps({"coverage": candidate.coverage, "matches": [asdict(match) for match in matches],
                           "reason_reference_revision": reference_version},
                          ensure_ascii=False, sort_keys=True)

    def _latest(self, con, actor: Actor, key: str):
        return con.execute(
            """SELECT * FROM extraction_revisions WHERE project_id=? AND observation_id=?
               ORDER BY revision DESC LIMIT 1""", (actor.project_id, key)
        ).fetchone()

    def _ref(self, actor: Actor, key: str, revision: int) -> Ref:
        return Ref(actor.project_id, "extraction", key, revision)

    def _insert(self, con, actor: Actor, key: str, revision: int, state: str,
                payload: str, note: str | None) -> Ref:
        con.execute("INSERT INTO extraction_revisions VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    (actor.project_id, key, revision, state, payload, actor.actor_id,
                     datetime.now(timezone.utc).isoformat(), note))
        ref = self._ref(actor, key, revision)
        original = Ref(actor.project_id, "observation", key, 1)
        self.lineage.add_edge(con, actor, ref, original, "derived_from")
        reference_revision = json.loads(payload).get("reason_reference_revision")
        if reference_revision is not None:
            source = Ref(actor.project_id, "reference_bundle", key, reference_revision)
            self.lineage.add_edge(con, actor, ref, source, "supported_by")
        return ref
