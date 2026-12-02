from collections import Counter
from dataclasses import asdict, dataclass
from datetime import datetime
from hashlib import sha256
import json
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

from geo_insight.casework.questions import Question, QuestionService, SamplingConditions
from geo_insight.core.access import Actor, Ref, Role, require_project, require_role
from geo_insight.core.store import Store
from geo_insight.evidence.lineage import LineageService
from geo_insight.observations.imports import Cohort, ObservationService


def _time(value: str) -> datetime:
    parsed = datetime.fromisoformat(value)
    if parsed.utcoffset() is None:
        raise ValueError("Sampling timestamps must have a time-zone offset")
    return parsed


@dataclass(frozen=True)
class SamplingProtocol:
    protocol_id: str
    digest: str
    conditions: SamplingConditions
    account_alias: str
    search_setting: str
    personalization: str
    rounds: tuple[tuple[str, ...], ...]
    questions: tuple[Question, ...]
    minimum: dict[str, int]
    normal: int
    expanded: int

    @property
    def mode(self) -> str:
        return self.conditions.mode

    @property
    def slots(self) -> tuple[tuple[int, Question], ...]:
        by_id = {question.question_id: question for question in self.questions}
        return tuple((number, by_id[key]) for number, row in enumerate(self.rounds, start=1) for key in row)

    @classmethod
    def from_dict(cls, data: dict) -> "SamplingProtocol":
        questions = tuple(Question(**question) for question in data["questions"])
        rounds = tuple(tuple(row) for row in data["rounds"])
        ids = {question.question_id for question in questions}
        if not rounds or not questions or len(ids) != len(questions) or any(
            len(row) != len(ids) or set(row) != ids for row in rounds
        ):
            raise ValueError("Each sampling round requires one slot per question")
        if _time(data["window_start"]) >= _time(data["window_end"]) or _time(data["frozen_at"]) > _time(data["window_start"]):
            raise ValueError("Invalid frozen sampling window")
        if data["session_protocol"] != "new_session":
            raise ValueError("Formal sampling requires independent new sessions")
        profiles = data["profiles"]
        if profiles["normal"]["captures"] != len(questions) * len(rounds):
            raise ValueError("Normal target must match frozen schedule")
        digest = sha256(json.dumps(data, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()
        return cls(
            data["protocol_id"], digest,
            SamplingConditions(
                data["platform"], data["mode"], data["timezone"], len(rounds),
                data["session_protocol"], data["window_start"], data["window_end"], digest,
            ),
            data["account_alias"], data["search_setting"], data["personalization"], rounds, questions,
            dict(profiles["minimum"]), profiles["normal"]["captures"], profiles["expanded"]["captures"],
        )

    @classmethod
    def read(cls, path: Path) -> "SamplingProtocol":
        if path.stat().st_size > 128 * 1024:
            raise ValueError("Sampling config exceeds size limit")
        return cls.from_dict(json.loads(path.read_text(encoding="utf-8-sig")))


@dataclass(frozen=True)
class SamplingRecord:
    question_id: str
    round_no: int
    slot: int
    session_fingerprint: str | None
    cohort: str
    source_type: str
    mode: str
    status: str
    has_reference: bool
    observation_id: str | None = None
    submitted_at: datetime | None = None


@dataclass(frozen=True)
class SamplingGate:
    minimum_passed: bool
    normal_target_met: bool
    valid_observations: int
    recommendation_n: int
    knowledge_n: int
    same_mode_q01: int
    target_counts: tuple[int, int, int]
    by_question: dict[str, int]
    absent_slots: tuple[int, ...]
    reference_observations: tuple[str, ...]
    failures: tuple[str, ...]
    qualified_observations: tuple[str, ...]


@dataclass(frozen=True)
class JaccardResult:
    state: str
    intersection: tuple[str, ...]
    union: tuple[str, ...]
    value: float | None


def jaccard(left: set[str] | None, right: set[str] | None) -> JaccardResult:
    if left is None or right is None:
        return JaccardResult("unknown", (), (), None)
    union = tuple(sorted(left | right))
    match = tuple(sorted(left & right))
    if not union:
        return JaccardResult("empty_union", (), (), None)
    return JaccardResult("measured", match, union, len(match) / len(union))


def check_records(protocol: SamplingProtocol, rows: list[SamplingRecord] | tuple[SamplingRecord, ...]) -> SamplingGate:
    slots = {index: (round_no, question) for index, (round_no, question) in enumerate(protocol.slots, start=1)}
    accepted = {}
    sessions = set()
    failures = []
    last_submission = None
    for index, row in sorted(enumerate(rows), key=lambda item: item[1].slot):
        desired = slots.get(row.slot)
        if (row.cohort != "formal" or row.source_type != "consumer_web" or row.mode != protocol.mode
            or row.status != "complete" or not row.session_fingerprint or desired is None
            or (row.round_no, row.question_id) != (desired[0], desired[1].question_id)
            or row.slot in accepted or row.session_fingerprint in sessions
            or (last_submission is not None and row.submitted_at is not None
                and row.submitted_at < last_submission)):
            failures.append(row.observation_id or f"entry-{index + 1}")
            continue
        accepted[row.slot] = row
        sessions.add(row.session_fingerprint)
        if row.submitted_at is not None:
            last_submission = row.submitted_at
    question_counts = Counter(row.question_id for row in accepted.values())
    question_data = {question.question_id: question for question in protocol.questions}
    intents = {question_data[key].intent for key in question_counts}
    recommendations = sum(count for key, count in question_counts.items() if question_data[key].kind == "recommendation")
    absent = tuple(sorted(slots.keys() - accepted.keys()))
    references = tuple(row.observation_id or f"slot-{key}" for key, row in sorted(accepted.items()) if row.has_reference)
    minimum = protocol.minimum
    return SamplingGate(
        len(accepted) >= minimum["captures"] and len(question_counts) >= minimum["questions"]
        and len(intents) >= minimum["intents"] and question_counts["Q01"] >= minimum["same_mode_q01"]
        and len(references) >= minimum["visible_references"],
        len(accepted) == protocol.normal, len(accepted), recommendations, len(accepted) - recommendations,
        question_counts["Q01"], (minimum["captures"], protocol.normal, protocol.expanded),
        dict(question_counts), absent, references, tuple(failures),
        tuple(row.observation_id or f"slot-{key}" for key, row in sorted(accepted.items())),
    )


@dataclass(frozen=True)
class BrandCandidate:
    name: str
    observation_ids: tuple[str, ...]
    website: str | None
    website_scope_state: str
    supporting_urls: tuple[str, ...]
    site_evidence: tuple[Ref, ...] = ()
    metric_scope: Ref | None = None
    entity_kind: str | None = None


class DeliveryTargetConflict(ValueError):
    """The run already has a distinct or ambiguous delivery target."""


class CaseService:
    def __init__(self, store: Store) -> None:
        self.store = store
        self.observations = ObservationService(store)

    def freeze(self, actor: Actor, protocol: SamplingProtocol) -> Ref:
        return QuestionService(self.store).freeze_questions(actor, list(protocol.questions), protocol.conditions)

    def check_sampling(self, actor: Actor, question_set: Ref, cohort: Cohort, protocol: SamplingProtocol) -> SamplingGate:
        require_project(actor, question_set.project_id)
        frozen = QuestionService(self.store).read(actor, question_set)
        if frozen.conditions.protocol_digest != protocol.digest:
            raise ValueError("Sampling config differs from frozen revision")
        start = _time(protocol.conditions.window_start)
        end = _time(protocol.conditions.window_end)
        rows = []
        for entry in self.observations.list(actor, cohort):
            if entry.question_set != question_set:
                continue
            raw = json.loads(self.observations.evidence.read_raw(actor, entry.original).decode("utf-8-sig"))
            metadata = raw.get("sampling")
            if not isinstance(metadata, dict):
                metadata = {}
            actual = _time(raw["submitted_at"])
            captured = _time(entry.captured_at)
            round_no = metadata.get("round")
            slot = metadata.get("slot")
            condition_ok = (
                entry.eligible_capture
                and metadata.get("protocol_digest") == protocol.digest
                and metadata.get("account_alias") == protocol.account_alias
                and metadata.get("search_setting") == protocol.search_setting
                and metadata.get("personalization") == protocol.personalization
                and raw["timezone"] == protocol.conditions.timezone
                and start <= actual <= captured < end
            )
            evidence = self.observations.effective_reference_view(actor, entry.ref)
            rows.append(SamplingRecord(
                entry.question_id, round_no if type(round_no) is int else 0, slot if type(slot) is int else 0,
                entry.session_fingerprint, entry.cohort, entry.source_type, entry.mode,
                entry.status if condition_ok else "condition_mismatch",
                bool(evidence.panel), entry.ref.object_id, actual,
            ))
        return check_records(protocol, rows)

    def record_candidate(self, actor: Actor, candidate: BrandCandidate, *,
                         selection: Literal["confirm", "reuse"] | None = None) -> Ref:
        require_role(actor, Role.OPERATOR)
        if not candidate.name.strip() or not candidate.observation_ids:
            raise ValueError("Brand candidate requires observation evidence")
        if candidate.website_scope_state not in {"verified", "not_checked", "blocked"}:
            raise ValueError("Unknown website scope")
        if candidate.entity_kind not in {None, "firm", "brand"}:
            raise ValueError("Unknown confirmed entity type")
        if candidate.website_scope_state == "verified" and not candidate.website:
            raise ValueError("Verified website scope requires an explicit website")
        if candidate.website_scope_state == "verified" and (not candidate.site_evidence or candidate.metric_scope is None):
            raise ValueError("Verified website scope requires verified public site evidence and a formal metric scope")
        for url in (*candidate.supporting_urls, *((candidate.website,) if candidate.website else ())):
            parsed = urlsplit(url)
            if parsed.scheme not in {"https", "http"} or not parsed.hostname or parsed.username is not None:
                raise ValueError("Invalid public evidence URL")
        valid = {row.ref.object_id for row in self.observations.list(actor, "formal") if row.eligible_capture}
        if not set(candidate.observation_ids) <= valid:
            raise ValueError("Candidate requires real formal observation evidence")
        content = json.dumps(asdict(candidate), ensure_ascii=False, sort_keys=True)
        key = sha256(content.encode()).hexdigest()
        ref = Ref(actor.project_id, "brand_candidate", key, 1)
        lineage = LineageService(self.store)
        with self.store.transaction() as con:
            if candidate.metric_scope:
                scope = candidate.metric_scope
                require_project(actor, scope.project_id)
                row = con.execute("SELECT payload FROM metric_snapshots WHERE project_id=? AND metric_id=?",
                                  (scope.project_id, scope.object_id)).fetchone()
                if scope.kind != "metrics" or scope.revision != 1 or row is None:
                    raise ValueError("Candidate metric scope is unavailable")
                metric = json.loads(row["payload"])
                if (metric["scope"]["cohort"] != "formal"
                    or not set(candidate.observation_ids) <= set(metric["denominator_members"])):
                    raise ValueError("Candidate observations must belong to the formal recommendation sample")
                if selection:
                    selected = self.delivery_targets(actor, scope, con=con)
                    if len(selected) > 1:
                        raise DeliveryTargetConflict("This run has ambiguous confirmed targets")
                    if selected:
                        from geo_insight.analytics.entities import normalized_name
                        from geo_insight.analytics.metrics import _url_key

                        selected_id, target = selected[0]
                        if selection == "reuse":
                            return Ref(actor.project_id, "brand_candidate", selected_id, 1)
                        if (normalized_name(target["name"]) != normalized_name(candidate.name)
                                or _url_key(target["website"]) != _url_key(candidate.website)):
                            raise DeliveryTargetConflict("A different target is already confirmed for this run")
            if candidate.site_evidence:
                target_url = urlsplit(candidate.website or "")
                host = (target_url.hostname or "").removeprefix("www.")
                for item in candidate.site_evidence:
                    require_project(actor, item.project_id)
                    rows = con.execute("SELECT requested_url, final_url FROM public_source_reads WHERE project_id=? AND raw_digest=?",
                                       (actor.project_id, item.object_id)).fetchall()
                    if item.kind != "raw_evidence" or item.revision != 1 or not any(
                        row["requested_url"] in {*candidate.supporting_urls, candidate.website}
                        and (urlsplit(row["final_url"]).hostname or "").removeprefix("www.") == host for row in rows
                    ):
                        raise ValueError("Candidate website evidence is outside the recorded official scope")
            inserted = con.execute("INSERT INTO brand_candidates VALUES (?, ?, ?) ON CONFLICT DO NOTHING",
                                   (actor.project_id, key, content))
            if inserted.rowcount:
                dependencies = [Ref(actor.project_id, "observation", item, 1) for item in candidate.observation_ids]
                dependencies.extend(candidate.site_evidence)
                if candidate.metric_scope:
                    dependencies.append(candidate.metric_scope)
                for dependency in dependencies:
                    lineage.add_edge(con, actor, ref, dependency, "derived_from")
        return ref

    def delivery_targets(self, actor: Actor, snapshot: Ref, *, con=None) -> tuple[tuple[str, dict], ...]:
        """Return the latest confirmation for each distinct target in this snapshot."""
        from geo_insight.analytics.entities import normalized_name
        from geo_insight.analytics.metrics import _url_key

        require_project(actor, snapshot.project_id)
        if snapshot.kind != "metrics" or snapshot.revision != 1:
            raise ValueError("A delivery target requires a metric snapshot")
        if con is None:
            with self.store.connection() as connection:
                return self.delivery_targets(actor, snapshot, con=connection)
        rows = con.execute(
            """SELECT candidate_id, payload FROM brand_candidates WHERE project_id=?
               AND json_extract(payload, '$.website_scope_state')='verified'
               AND json_extract(payload, '$.metric_scope.object_id')=? ORDER BY rowid""",
            (actor.project_id, snapshot.object_id),
        )
        targets = {}
        for row in rows:
            candidate = json.loads(row["payload"])
            if candidate.get("metric_scope") == asdict(snapshot):
                identity = normalized_name(candidate["name"]), _url_key(candidate["website"])
                targets[identity] = (row["candidate_id"], candidate)
        return tuple(targets.values())

    def current_delivery_target(self, actor: Actor, snapshot: Ref, *, con=None) -> tuple[str, dict] | None:
        targets = self.delivery_targets(actor, snapshot, con=con)
        return targets[0] if len(targets) == 1 else None

    def confirm_run_target(self, actor: Actor, run_id: str, name: str, website: str,
                           supporting_urls: tuple[str, ...] = (),
                           observation_ids: tuple[str, ...] = (),
                           entity_kind: str | None = None) -> Ref:
        """Record a human-confirmed target for one live collection run.

        The run's metric snapshot and captured site evidence are resolved here, then the
        candidate goes through :meth:`record_candidate` so the formal gates still apply.
        """
        require_role(actor, Role.OPERATOR)
        if not run_id.strip() or len(run_id) > 120 or not name.strip():
            raise ValueError("A confirmed target requires a run and a brand name")
        parsed = urlsplit(website)
        if parsed.scheme not in {"https", "http"} or not parsed.hostname or parsed.username is not None:
            raise ValueError("A confirmed target requires a public website URL")
        host = parsed.hostname.removeprefix("www.")
        with self.store.connection() as con:
            rows = con.execute(
                """SELECT metric_id, payload FROM metric_snapshots WHERE project_id=?
                   AND json_extract(payload, '$.scope.collection_run_id')=?
                   AND json_extract(payload, '$.scope.source_type')='consumer_web'""",
                (actor.project_id, run_id)).fetchall()
            if len(rows) > 1:
                downstream = con.execute(
                    "SELECT metric_id FROM collection_research WHERE project_id=? AND run_id=?",
                    (actor.project_id, run_id)).fetchone()
                rows = [row for row in rows if downstream and row["metric_id"] == downstream["metric_id"]]
            if len(rows) != 1:
                raise ValueError("A target requires exactly one consumer-web metric snapshot for the run")
            metric = json.loads(rows[0]["payload"])
            captured = con.execute(
                """SELECT raw_digest, requested_url, final_url FROM public_source_reads
                   WHERE project_id=? ORDER BY requested_url""", (actor.project_id,)).fetchall()
        if metric["scope"]["cohort"] != "formal":
            raise ValueError("Target confirmation requires a live consumer-web collection run")
        members = tuple(metric["denominator_members"])
        if not members:
            raise ValueError("A confirmed target requires recommendation samples from the run")
        chosen = tuple(observation_ids) or members
        if not set(chosen) <= set(members):
            raise ValueError("Confirmed target observations must belong to the run's recommendation sample")
        site = [row for row in captured
                if (urlsplit(row["requested_url"]).hostname or "").removeprefix("www.") == host
                and (urlsplit(row["final_url"]).hostname or "").removeprefix("www.") == host]
        if not site:
            raise ValueError("Capture the confirmed website before recording the target")
        pages = tuple(sorted({row["requested_url"] for row in site}))
        if supporting_urls:
            if not set(supporting_urls) <= set(pages):
                raise ValueError("Supporting URLs must come from the captured website reads")
            pages = tuple(dict.fromkeys([website, *supporting_urls]))
        evidence = tuple(Ref(actor.project_id, "raw_evidence", row["raw_digest"], 1)
                         for row in site if row["requested_url"] in pages)
        metric_scope = Ref(actor.project_id, "metrics", rows[0]["metric_id"], 1)
        return self.record_candidate(actor, BrandCandidate(
            name, chosen, website, "verified", pages, evidence, metric_scope, entity_kind,
        ), selection="confirm")
