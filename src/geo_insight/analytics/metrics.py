from collections import defaultdict
from collections.abc import Mapping
from dataclasses import asdict, dataclass
from datetime import datetime
from hashlib import sha256
import json
from urllib.parse import urlsplit, urlunsplit

from geo_insight.analytics.extraction import ExtractionRevision, ExtractionService
from geo_insight.casework.acceptance import CaseService, SamplingProtocol
from geo_insight.casework.questions import QuestionService
from geo_insight.core.access import Actor, Ref, Role, require_project, require_role
from geo_insight.core.store import Store
from geo_insight.evidence.lineage import LineageService
from geo_insight.observations.imports import Cohort, Observation, ObservationService, ReferenceView


METHOD_VERSION = "consumer-observation-v4"


@dataclass(frozen=True)
class MetricQuery:
    question_set: Ref
    cohort: Cohort
    mode: str
    window_start: str | None = None
    window_end: str | None = None
    collection_run_id: str | None = None
    source_type: str = "consumer_web"


@dataclass(frozen=True)
class Rate:
    numerator_members: tuple[str, ...]
    denominator_members: tuple[str, ...]
    unknown_members: tuple[str, ...]
    state: str
    value: float | None
    preview_value: float | None


@dataclass(frozen=True)
class EntityRates:
    name: str
    kind: str
    mention: Rate
    recommendation: Rate
    top1: Rate
    top3: Rate
    intent_coverage: Rate
    candidate_mention_members: tuple[str, ...]


@dataclass(frozen=True)
class ReferenceRates:
    panel: Rate
    inline: Rate


@dataclass(frozen=True)
class MetricSnapshot:
    ref: Ref
    scope: MetricQuery
    method_version: str
    denominator_members: tuple[str, ...]
    unknown_members: tuple[str, ...]
    knowledge_members: tuple[str, ...]
    knowledge_intent_members: dict[str, tuple[str, ...]]
    knowledge_intent_coverage: Rate
    extracted_members: tuple[str, ...]
    ranked: Rate
    entities: dict[str, EntityRates]
    pages: dict[str, ReferenceRates]
    domains: dict[str, ReferenceRates]
    panel_checked_members: tuple[str, ...]
    inline_checked_members: tuple[str, ...]
    duplicate_capture_members: tuple[str, ...]
    unverified_capture_members: tuple[str, ...]


def _members(values) -> tuple[str, ...]:
    return tuple(sorted(set(values)))


def _rate(matches, population, unknown=()) -> Rate:
    numerator = _members(matches)
    denominator = _members(population)
    unresolved = _members(unknown)
    if not denominator:
        return Rate(numerator, denominator, unresolved, "no_data", None, None)
    if unresolved:
        reviewed = len(denominator) - len(unresolved)
        preview = len(numerator) / reviewed if reviewed else None
        return Rate(numerator, denominator, unresolved, "pending_review", None, preview)
    return Rate(numerator, denominator, (), "calculated", len(numerator) / len(denominator), None)


def _iso(value: str | None) -> datetime | None:
    if value is None:
        return None
    parsed = datetime.fromisoformat(value)
    if parsed.utcoffset() is None:
        raise ValueError("Metric time window must supply offsets")
    return parsed


def _url_key(url: str) -> tuple[str, str] | None:
    try:
        parts = urlsplit(url)
        host = parts.hostname
        port = parts.port
    except ValueError:
        return None
    if parts.scheme not in {"http", "https"} or not host or parts.username is not None:
        return None
    host = host.lower().rstrip(".")
    authority = f"[{host}]" if ":" in host else host
    if port is not None and port != {"http": 80, "https": 443}[parts.scheme]:
        authority += f":{port}"
    return urlunsplit((parts.scheme, authority, parts.path or "/", parts.query, "")), host


def _inline_targets_resolved(view: ReferenceView) -> bool:
    """Every visible anchor must resolve to a direct URL or a panel entry with a URL."""
    panel_urls = {
        entry.get("ordinal"): entry.get("url")
        for entry in view.panel
        if isinstance(entry, dict) and entry.get("url")
    }
    for marker in view.inline:
        if not isinstance(marker, dict):
            return False
        if marker.get("url"):
            continue
        if marker.get("panel_ordinal") in panel_urls:
            continue
        return False
    return True


def _reference_rates(views: dict[str, ReferenceView], *, direct_inline_urls: bool = False):
    checked_panel = set()
    checked_inline = set()
    panel_by_dimension = (defaultdict(set), defaultdict(set))
    inline_by_dimension = (defaultdict(set), defaultdict(set))
    for observation_id, view in views.items():
        panel_known = (view.panel_state in {"observed", "not_displayed"} if view.panel_state is not None else
                       view.state in {"not_displayed", "panel_and_inline_observed", "panel_observed", "panel_only_observed"})
        inline_known = (view.inline_state in {"observed", "not_displayed"} if view.inline_state is not None else
                        view.state in {"not_displayed", "panel_and_inline_observed", "inline_observed", "panel_only_observed"})
        if view.inline_state == "observed" and not _inline_targets_resolved(view):
            # Visible anchors with an unknown target keep the whole inline category unknown;
            # their evidence stays readable but they never become checked misses or hits.
            inline_known = False
        if panel_known:
            checked_panel.add(observation_id)
        if inline_known:
            checked_inline.add(observation_id)
        inline_ordinals = {marker.get("panel_ordinal") for marker in view.inline
                           if view.inline_state is None or not marker.get("url")}
        for entry in view.panel:
            url = entry.get("url") if isinstance(entry, dict) else entry
            keys = _url_key(url) if isinstance(url, str) else None
            if keys is None:
                continue
            if panel_known or view.panel_state is None:
                for dimension, key in enumerate(keys):
                    panel_by_dimension[dimension][key].add(observation_id)
            if ((inline_known or view.inline_state is None) and isinstance(entry, dict)
                    and entry.get("ordinal") is not None and entry["ordinal"] in inline_ordinals):
                for dimension, key in enumerate(keys):
                    inline_by_dimension[dimension][key].add(observation_id)
        if not inline_known and view.inline_state is not None:
            continue
        for marker in view.inline:
            url = marker.get("url") if direct_inline_urls or view.inline_state is not None else None
            keys = _url_key(url) if isinstance(url, str) else None
            if keys is not None:
                for dimension, key in enumerate(keys):
                    inline_by_dimension[dimension][key].add(observation_id)
    unknown_panel = set(views) - checked_panel
    unknown_inline = set(views) - checked_inline
    output = []
    for panel, inline in zip(panel_by_dimension, inline_by_dimension):
        output.append({
            key: ReferenceRates(_rate(panel[key] & checked_panel, views, unknown_panel),
                                _rate(inline[key] & checked_inline, views, unknown_inline))
            for key in sorted(set(panel) | set(inline))
        })
    return *output, _members(checked_panel), _members(checked_inline)


def _deduplicate_captures(entries: list[Observation]) -> tuple[list[Observation], tuple[str, ...]]:
    observations = {}
    duplicates = []
    for entry in sorted(entries, key=lambda row: (datetime.fromisoformat(row.captured_at), row.ref.object_id)):
        key = entry.question_id, entry.session_fingerprint
        if key in observations:
            duplicates.append(entry.ref.object_id)
        else:
            observations[key] = entry
    return sorted(observations.values(), key=lambda row: row.ref.object_id), _members(duplicates)


def _entity_rates(extractions: dict[str, ExtractionRevision], recommendation: dict[str, str]):
    known = {key: result for key, result in extractions.items()
             if result.state == "approved" and result.coverage == "complete"}
    unknown = set(recommendation) - set(known)
    intents = set(recommendation.values())
    unknown_intents = {intent for intent in intents if any(
        member in unknown for member, assigned in recommendation.items() if assigned == intent
    )}
    entity_info = {}
    candidates = defaultdict(set)
    matched = defaultdict(lambda: [set(), set(), set(), set()])
    ranked = set()
    for member, result in extractions.items():
        for item in result.entity_matches:
            if not item.entity_key:
                continue
            entity_info.setdefault(item.entity_key, (item.name, item.kind))
            if member not in known:
                candidates[item.entity_key].add(member)
                continue
            mention, recommended, top1, top3 = matched[item.entity_key]
            mention.add(member)
            if item.stance != "recommended":
                continue
            recommended.add(member)
            if item.rank is not None:
                ranked.add(member)
                if item.rank == 1:
                    top1.add(member)
                if item.rank <= 3:
                    top3.add(member)
    results = {}
    for key, info in sorted(entity_info.items()):
        mention, recommended, top1, top3 = matched[key]
        known_intents = {recommendation[member] for member in mention}
        # An already observed intent can count towards the provisional coverage numerator.
        # A missing extraction in another member still prevents a final rate for that scope.
        verified_intents = known_intents - unknown_intents
        results[key] = EntityRates(
            *info, *(_rate(members, recommendation, unknown) for members in (mention, recommended, top1, top3)),
            _rate(verified_intents, intents, unknown_intents),
            _members(candidates[key]),
        )
    return results, _rate(ranked, recommendation, unknown), _members(unknown), _members(known)


class MetricService:
    def __init__(self, store: Store) -> None:
        self.store = store
        self.observations = ObservationService(store)
        self.extractions = ExtractionService(store)
        self.lineage = LineageService(store)

    def compute_metrics(self, actor: Actor, query: MetricQuery, *,
                        protocol: SamplingProtocol | None = None,
                        reference_revisions: Mapping[str, int] | None = None,
                        extraction_revisions: Mapping[str, int] | None = None) -> MetricSnapshot:
        require_role(actor, Role.OPERATOR, Role.REVIEWER)
        question_set = QuestionService(self.store).read(actor, query.question_set)
        questions = {question.question_id: question for question in question_set.questions}
        start = _iso(query.window_start or question_set.conditions.window_start)
        end = _iso(query.window_end or question_set.conditions.window_end)
        if start is not None and end is not None and start >= end:
            raise ValueError("Metric window end must follow its start")
        if not query.mode.strip() or query.cohort not in {"exploratory", "formal"}:
            raise ValueError("Invalid metric scope")
        with self.store.transaction() as con:
            qualified = None
            submitted = None
            if query.collection_run_id is not None:
                collection = con.execute("SELECT mode, plan FROM collection_runs WHERE project_id=? AND run_id=?",
                                         (actor.project_id, query.collection_run_id)).fetchone()
                if collection is None:
                    raise LookupError("Collection does not exist in this project")
                plan = json.loads(collection["plan"])
                consumer = collection["mode"] == "browser_live"
                expected = ("formal", "consumer_web") if consumer else ("exploratory", "fixture")
                if (query.cohort, query.source_type) != expected or Ref(**plan["question_set"]) != query.question_set:
                    raise ValueError("Metric scope differs from the frozen collection")
                submitted = {row[0]: row[1] for row in con.execute("""SELECT observation_id, intent_at FROM collection_slots
                              WHERE project_id=? AND run_id=? AND state='imported'""",
                                                             (actor.project_id, query.collection_run_id))}
                qualified = set(submitted)
            elif query.source_type != "consumer_web":
                raise ValueError("Non-consumer metrics require an explicit collection scope")
            elif query.cohort == "formal" and question_set.conditions.protocol_digest is not None:
                if protocol is None:
                    raise ValueError("Formal metrics require the frozen sampling protocol")
                gate = CaseService(self.store).check_sampling(actor, query.question_set, query.cohort, protocol)
                qualified = set(gate.qualified_observations)
            eligible: list[Observation] = []
            unverified = []
            for entry in self.observations.list(actor, query.cohort):
                if entry.question_set != query.question_set or entry.mode != query.mode:
                    continue
                if entry.source_type != query.source_type or entry.status != "complete":
                    continue
                if query.collection_run_id is not None and entry.ref.object_id not in qualified:
                    continue
                timestamp = submitted[entry.ref.object_id] if submitted is not None else entry.captured_at
                stamp = _iso(timestamp)
                if stamp is None:
                    unverified.append(entry.ref.object_id)
                    continue
                if (start is None or stamp >= start) and (end is None or stamp < end):
                    valid = entry.eligible_capture if query.source_type == "consumer_web" else bool(
                        entry.answer.strip() and entry.session_fingerprint)
                    if valid and (qualified is None or entry.ref.object_id in qualified):
                        eligible.append(entry)
                    else:
                        unverified.append(entry.ref.object_id)
            eligible, duplicates = _deduplicate_captures(eligible)
            recommendation = {
                row.ref.object_id: questions[row.question_id].intent for row in eligible
                if questions[row.question_id].kind == "recommendation"
            }
            knowledge_groups = {question.intent: [] for question in questions.values()
                                if question.kind == "knowledge"}
            for row in eligible:
                if questions[row.question_id].kind == "knowledge":
                    knowledge_groups[questions[row.question_id].intent].append(row.ref.object_id)
            knowledge = _members(member for members in knowledge_groups.values() for member in members)
            knowledge_by_intent = {intent: _members(members) for intent, members in sorted(knowledge_groups.items())}
            knowledge_coverage = _rate((intent for intent, members in knowledge_groups.items() if members),
                                       knowledge_groups)
            analyses = {}
            known_extractions = {}
            pins = dict(reference_revisions or {})
            extraction_pins = dict(extraction_revisions or {})
            eligible_ids = {row.ref.object_id for row in eligible}
            if not pins.keys() <= eligible_ids:
                raise ValueError("Reference revision is outside the metric scope")
            if any(type(revision) is not int or revision < 0 for revision in pins.values()):
                raise ValueError("Invalid reference revision")
            if not extraction_pins.keys() <= eligible_ids:
                raise ValueError("Extraction revision is outside the metric scope")
            if any(type(revision) is not int or revision < 0 for revision in extraction_pins.values()):
                raise ValueError("Invalid extraction revision")
            views = {
                row.ref.object_id: self.observations.effective_reference_view(
                    actor, row.ref, pins.get(row.ref.object_id),
                )
                for row in eligible
            }
            for row in eligible:
                revision = extraction_pins.get(row.ref.object_id)
                if revision is None:
                    found = self.extractions.current(actor, row.ref)
                elif revision:
                    found = self.extractions.read(actor, Ref(actor.project_id, "extraction", row.ref.object_id, revision))
                else:
                    found = None
                if found is not None:
                    known_extractions[row.ref.object_id] = found
                    if row.ref.object_id in recommendation:
                        analyses[row.ref.object_id] = found
            entities, ranked, unknown, known = _entity_rates(analyses, recommendation)
            pages, domains, panel_checked, inline_checked = _reference_rates(
                views, direct_inline_urls=query.collection_run_id is not None,
            )
            inputs = [(asdict(row.ref), views[row.ref.object_id].revision,
                       known_extractions[row.ref.object_id].ref.revision if row.ref.object_id in known_extractions else 0)
                      for row in eligible]
            scope = asdict(query)
            version = METHOD_VERSION if query.collection_run_id is None else "collection-observation-v1"
            if any(view.panel_state is not None or view.inline_state is not None for view in views.values()):
                version = "consumer-observation-v6" if query.collection_run_id is None else "collection-observation-v3"
            if query.collection_run_id is None:
                scope.pop("collection_run_id")
                scope.pop("source_type")
            digest = sha256(json.dumps([version, scope, inputs, duplicates, unverified], sort_keys=True).encode()).hexdigest()
            ref = Ref(actor.project_id, "metrics", digest, 1)
            snapshot = MetricSnapshot(ref, query, version, _members(recommendation), unknown,
                                      knowledge, knowledge_by_intent, knowledge_coverage, known, ranked, entities, pages, domains,
                                      panel_checked, inline_checked,
                                      duplicates, _members(unverified))
            written = con.execute("INSERT INTO metric_snapshots VALUES (?, ?, ?) ON CONFLICT DO NOTHING",
                                  (actor.project_id, digest, json.dumps(asdict(snapshot), ensure_ascii=False)))
            if written.rowcount:
                self.lineage.add_edge(con, actor, ref, query.question_set, "derived_from")
                for row in eligible:
                    self.lineage.add_edge(con, actor, ref, row.ref, "derived_from")
                    self.lineage.add_edge(con, actor, row.ref, row.original, "supported_by")
                    evidence = views[row.ref.object_id].original
                    if evidence is not None:
                        bundle = Ref(actor.project_id, "reference_bundle", row.ref.object_id, views[row.ref.object_id].revision)
                        self.lineage.add_edge(con, actor, ref, bundle, "supported_by")
                        self.lineage.add_edge(con, actor, bundle, evidence, "supported_by")
                    if row.ref.object_id in known_extractions:
                        revision = known_extractions[row.ref.object_id].ref
                        self.lineage.add_edge(con, actor, ref, revision, "derived_from")
                        self.lineage.add_edge(con, actor, revision, row.ref, "derived_from")
        return snapshot

    def read_snapshot(self, actor: Actor, ref: Ref) -> dict:
        require_project(actor, ref.project_id)
        if ref.kind != "metrics" or ref.revision != 1:
            raise LookupError("Expected metric snapshot reference")
        with self.store.connection() as con:
            row = con.execute("SELECT payload FROM metric_snapshots WHERE project_id=? AND metric_id=?",
                              (actor.project_id, ref.object_id)).fetchone()
        if row is None:
            raise LookupError("Metric snapshot does not exist")
        return json.loads(row["payload"])

    def inputs_are_current(self, actor: Actor, ref: Ref) -> bool:
        """True only when a snapshot still matches every current member and evidence revision.

        The comparison uses the immutable lineage edges written by :meth:`compute_metrics`, so a
        later approved extraction or reference revision makes the stored snapshot stale even though
        its payload and members are unchanged.
        """
        snapshot = self.read_snapshot(actor, ref)
        members = set(snapshot["denominator_members"]) | set(snapshot["knowledge_members"])
        if not members:
            return False
        with self.store.connection() as con:
            edges = con.execute(
                """SELECT parent_kind, parent_id, parent_revision FROM lineage_edges
                   WHERE project_id=? AND child_kind='metrics' AND child_id=? AND child_revision=1""",
                (actor.project_id, ref.object_id),
            ).fetchall()
        recorded_refs = {row["parent_id"]: row["parent_revision"] for row in edges
                         if row["parent_kind"] == "reference_bundle"}
        recorded_extractions = {row["parent_id"]: row["parent_revision"] for row in edges
                                if row["parent_kind"] == "extraction"}
        recorded_members = {row["parent_id"] for row in edges if row["parent_kind"] == "observation"}
        if recorded_members != members:
            return False
        if not set(recorded_refs) <= members or not set(recorded_extractions) <= members:
            return False
        for object_id in members:
            observation = Ref(actor.project_id, "observation", object_id, 1)
            view = self.observations.effective_reference_view(actor, observation)
            extraction = self.extractions.current(actor, observation)
            recorded_view = recorded_refs.get(object_id)
            if view.original is not None:
                if recorded_view != view.revision:
                    return False
            elif recorded_view is not None:
                return False
            current_extraction = extraction.ref.revision if extraction is not None else 0
            if current_extraction:
                if recorded_extractions.get(object_id) != current_extraction:
                    return False
            elif object_id in recorded_extractions:
                return False
        return True
