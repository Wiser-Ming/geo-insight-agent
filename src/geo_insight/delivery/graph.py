from dataclasses import asdict, replace
from datetime import datetime, timezone
import json
from math import isfinite
import re
from typing import Literal, TypedDict
from urllib.error import HTTPError
from urllib.parse import urlsplit

from langgraph.graph import END, START, StateGraph

from geo_insight.agent.budgets import BudgetExceeded
from geo_insight.agent.live import LiveModel, LiveSession
from geo_insight.agent.run_store import RunService
from geo_insight.analytics.comparison import BrandScope
from geo_insight.analytics.entities import check_entity_key, entity_key, firm_key, normalized_name
from geo_insight.analytics.metrics import MetricService
from geo_insight.collection.scheduler import sampling_summary
from geo_insight.core.access import Actor, Ref, require_project
from geo_insight.core.store import Store
from geo_insight.delivery.artifacts import ArtifactRequest, ArtifactService, DraftText, FactBinding, draft_checksum
from geo_insight.delivery.business_delivery import (BusinessGenerationIncomplete, build_business_plan, finish_business_answer,
    apply_grounded_plan, persist_grounded_strategies)
from geo_insight.delivery.channels import (
    ChannelAssessmentInput, ChannelCheck, ChannelFee, ChannelService, CHANNEL_CHECKS,
)
from geo_insight.delivery.channel_authority import EMAIL
from geo_insight.delivery.channel_registry import ChannelRegistry
from geo_insight.delivery.collection_report import delivery_analysis
from geo_insight.delivery.live_content import generate_draft, model_claim_review
from geo_insight.delivery.editorial import (ObservedQuestion, compose_content_article, compose_website_draft,
                                            observed_channels, quotable_anchors)
from geo_insight.knowledge.claims import ClaimInput, ClaimService, SemanticCheck
from geo_insight.observations.imports import ObservationService
from geo_insight.security.redaction import public_condition, public_reference_url, redact_reference_urls
from geo_insight.web.rendering import PREVIEW_CSP, isolated_preview


DeliveryProvenance = Literal["fixture", "browser_live", "historical_replay"]


class DeliveryState(TypedDict, total=False):
    delivery_key: str
    scope: dict
    provenance: DeliveryProvenance
    research: dict
    sampling_state: str
    sampling_detail: dict
    assessed_at: str
    analysis: dict
    drafts: dict
    business_plan: dict
    publishing: list[dict]
    channel_bindings: list[dict]
    result: dict


class PartialGroundedDrafts(RuntimeError):
    def __init__(self, pending, scope):
        super().__init__('Website generation did not complete after content generation')
        self.pending = pending
        self.scope = scope


def _metric_claims(store: Store, actor: Actor, snapshot: Ref, target: dict | None, view: dict) -> list[dict]:
    """Project one metric claim from the immutable snapshot, never from the report view.

    The snapshot payload is authoritative for members, state and value.  Any inconsistency yields an
    ``unknown`` claim with a null value and a low-sensitivity reason code; the report view is only
    used as a cross-check and can never add or repair a number.
    """
    if not target:
        return []
    payload = MetricService(store).read_snapshot(actor, snapshot)
    key, kind, reason = _target_entity_key(payload, target)
    claim_id = f"metric:{key or 'unresolved'}:recommendation"
    entity = (payload.get("entities") or {}).get(key) if key else None
    rate = (entity or {}).get("recommendation") or {}
    population = set(payload["denominator_members"])
    numerator = tuple(rate.get("numerator_members") or ())
    denominator = tuple(rate.get("denominator_members") or ())
    unknown = tuple(rate.get("unknown_members") or ())
    if reason == "entity_missing":
        # The snapshot has no approved entity binding; the recommendation denominator stays visible
        # while the rate itself remains unknown.
        denominator = tuple(payload["denominator_members"])
        unknown = denominator
    if reason is None:
        reason = _rate_problem(rate, numerator, denominator, unknown, population)
    if reason is None:
        reason = _view_problem(view, key, (entity or {}).get("name"), rate)
    value = rate.get("value") if reason is None else None
    statement = (f"当前快照中 {target.get('name')} 推荐命中 {len(numerator)}/{len(denominator)}"
                 if reason is None else f"当前快照中 {target.get('name')} 推荐率待核")
    return [{"claim_id": claim_id, "kind": "metric", "entity_key": key, "entity_kind": kind,
             "statement": statement, "fact_state": "supported" if reason is None else "unknown",
             "state": rate.get("state"), "reason": reason, "evidence": asdict(snapshot),
             "numerator_members": numerator, "denominator_members": denominator,
             "unknown_members": unknown, "value": value}]


def _target_entity_key(payload: dict, target: dict) -> tuple[str | None, str | None, str | None]:
    """Resolve the target to exactly one canonical entity key of its confirmed type.

    A confirmed target carries its entity type; legacy legal-firm targets without a declared type
    use the explicit ``firm:`` rule.  A same-name entity of another type is never substituted.
    """
    entities = payload.get("entities") or {}
    name = normalized_name(target.get("name") or "")
    if not name:
        return None, None, "target_name_missing"
    declared = target.get("entity_key")
    kind = target.get("entity_kind")
    if kind is not None and kind not in {"firm", "brand"}:
        return None, None, "entity_kind_invalid"
    if declared:
        declared_kind = declared.split(":", 1)[0]
        if kind is not None and kind != declared_kind:
            return None, None, "entity_kind_mismatch"
        try:
            check_entity_key(declared, declared_kind)
        except ValueError:
            return None, None, "entity_key_invalid"
        item = entities.get(declared)
        if item is None or normalized_name(item.get("name") or "") != name:
            return None, None, "entity_missing"
        if item.get("kind") not in {None, declared_kind}:
            return None, None, "entity_kind_mismatch"
        return declared, declared_kind, None
    # Legacy targets without a declared type keep the documented law-firm key rule.
    required = kind or "firm"
    candidate = entity_key(target.get("name"), required)
    item = entities.get(candidate)
    if item is None or normalized_name(item.get("name") or "") != name:
        return None, None, "entity_missing"
    if item.get("kind") not in {None, required}:
        return None, None, "entity_kind_mismatch"
    return candidate, required, None


def _rate_problem(rate: dict, numerator: tuple, denominator: tuple, unknown: tuple,
                  population: set) -> str | None:
    if rate.get("state") != "calculated":
        return "rate_not_calculated"
    if not denominator:
        return "empty_denominator"
    if unknown:
        return "unknown_members_present"
    if len(set(numerator)) != len(numerator) or len(set(denominator)) != len(denominator):
        return "duplicate_members"
    if not set(numerator) <= set(denominator):
        return "numerator_outside_denominator"
    if not set(denominator) <= population:
        return "members_outside_snapshot"
    value = rate.get("value")
    if value is None or isinstance(value, bool) or not isinstance(value, (int, float)) or not isfinite(value):
        return "value_missing"
    if not 0.0 <= value <= 1.0:
        return "value_out_of_range"
    if abs(value - len(set(numerator)) / len(set(denominator))) > 1e-12:
        return "value_mismatch"
    return None


def _view_problem(view: dict, key: str, entity_name: str | None, rate: dict) -> str | None:
    items = list((view.get("brand_analysis") or {}).values())
    if not items:
        return None
    matches = [item for item in items if item.get("entity_key") == key]
    if not matches:
        return None
    item = matches[0]
    projection = item.get("recommendation") or {}
    for field in ("state", "value"):
        if field in projection and projection[field] != rate.get(field):
            return "view_mismatch"
    for field in ("numerator_members", "denominator_members", "unknown_members"):
        if field in projection and tuple(projection[field] or ()) != tuple(rate.get(field) or ()):
            return "view_mismatch"
    return None


def _sampling_detail(store: Store, run: Ref) -> dict:
    with store.connection() as con:
        row = con.execute("SELECT plan, state FROM collection_runs WHERE project_id=? AND run_id=?",
                          (run.project_id, run.object_id)).fetchone()
        if row is None:
            return {}
        slots = [dict(slot) for slot in con.execute(
            "SELECT slot_id, position, state, observation_id FROM collection_slots "
            "WHERE project_id=? AND run_id=? ORDER BY position",
            (run.project_id, run.object_id)).fetchall()]
    return sampling_summary(json.loads(row["plan"]), slots, row["state"])


def _current_review_findings(store: Store, actor: Actor, drafts: dict) -> dict[tuple, dict]:
    """Per-fact conclusions from the latest review of each *current* artifact revision.

    Both approved and `changes_requested` reviews are authoritative for their own revision; an old
    review id, an old draft checksum or a different evidence reference never supplies support.
    """
    findings = {}
    refs = {(item["ref"]["object_id"], item["ref"]["revision"]) for item in drafts["artifacts"]}
    with store.connection() as con:
        for object_id, revision in refs:
            row = con.execute(
                """SELECT payload FROM artifact_reviews WHERE project_id=?
                   AND json_extract(payload,'$.result.artifact.object_id')=?
                   AND json_extract(payload,'$.result.artifact.revision')=?
                   ORDER BY rowid DESC LIMIT 1""",
                (actor.project_id, object_id, revision)).fetchone()
            version = con.execute(
                "SELECT payload FROM artifact_revisions WHERE project_id=? AND artifact_id=? AND revision=?",
                (actor.project_id, object_id, revision)).fetchone()
            if row is None or version is None:
                continue
            data = json.loads(row["payload"])
            command = data.get("command") or {}
            result = data.get("result") or {}
            checksum = command.get("reviewed_body_sha256")
            if checksum is not None and checksum != draft_checksum(json.loads(version["payload"])):
                continue
            for finding in command.get("findings", ()):
                findings[(object_id, revision, finding.get("fact_id"))] = {
                    **finding, "review_ref": result.get("ref"), "review_state": result.get("state"),
                }
    return findings


def _claim_status(drafts: dict, findings: dict | None = None, members: set[str] | None = None) -> list[dict]:
    rows = []
    for artifact in drafts["artifacts"]:
        facts = {fact.get("fact_id"): fact for fact in artifact.get("evidence", ())}
        for claim in artifact.get("claims", ()):
            fact = facts.get(claim.get("claim_id"), {})
            semantic = claim.get("semantic_state")
            evidence = claim.get("evidence") or {}
            ref = artifact.get("ref") or {}
            finding = (findings or {}).get((ref.get("object_id"), ref.get("revision"), claim.get("claim_id")))
            if finding and finding.get("evidence") and finding["evidence"] != evidence:
                finding = None
            in_scope = (members is None or evidence.get("kind") != "observation"
                        or evidence.get("object_id") in members)
            if not in_scope:
                fact_state, reason, assessor, review_ref = "out_of_scope", "样本外证据不构成本次结论", claim.get("assessor"), None
            elif finding and finding.get("state") in {"supported", "partial", "conflicting", "unknown"}:
                fact_state = finding["state"]
                reason = "专业审核逐条结论"
                assessor = "professional_review"
                review_ref = finding.get("review_ref")
            elif semantic == "supported" and claim.get("assessor") != "deterministic_literal_verifier":
                fact_state, reason, assessor, review_ref = "supported", claim.get("reason"), claim.get("assessor"), None
            elif semantic in {"partial", "conflicting", "unrelated"}:
                fact_state, reason, assessor, review_ref = semantic, claim.get("reason"), claim.get("assessor"), None
            else:
                fact_state, reason, assessor, review_ref = "unknown", claim.get("reason"), claim.get("assessor"), None
            rows.append({
                "claim_id": claim.get("claim_id"),
                "artifact": artifact.get("ref"),
                "artifact_kind": artifact.get("kind"),
                "statement": fact.get("statement"),
                "anchor_state": "verified" if claim.get("structural_ok") else "failed",
                "scope_state": "in_scope" if in_scope else "out_of_scope",
                "fact_state": fact_state,
                "semantic_state": semantic,
                "assessor": assessor,
                "review_ref": review_ref,
                "review_state": finding.get("review_state") if finding else None,
                "evidence": evidence,
                "reason": reason,
                "research_gap": claim.get("research_gap"),
                "risk_codes": claim.get("risk_codes", ()),
            })
    return rows


def _fact_support(state: DeliveryState, counts: dict) -> str:
    """Summarize per-claim fact states independently from the professional review layer."""
    total = sum(counts.values())
    if not total:
        return "unknown"
    if counts.get("conflicting"):
        return "conflicting"
    if counts.get("supported") == total:
        return "supported"
    if counts.get("supported"):
        return "partial"
    if counts.get("unknown"):
        return "unknown"
    if counts.get("out_of_scope"):
        return "out_of_scope"
    return "partial"


def _delivery_status(state: DeliveryState, drafts: dict, publishing: list[dict],
                     claim_rows: list[dict] | None = None) -> dict:
    detail = state.get("sampling_detail") or {}
    kinds = {item["kind"] for item in drafts["artifacts"]}
    claims = [claim for artifact in drafts["artifacts"] for claim in artifact.get("claims", ())]
    if claim_rows is None:
        supported = [claim for claim in claims if claim.get("semantic_state") == "supported"]
        literal = ("verified" if claims and len(supported) == len(claims)
                   else "partial" if supported else "unknown")
    else:
        literal = ("verified" if claim_rows and all(row["anchor_state"] == "verified" for row in claim_rows)
                   else "partial" if any(row["anchor_state"] == "verified" for row in claim_rows) else "unknown")
    artifact_states = [str(artifact.get("state") or "pending_review") for artifact in drafts["artifacts"]]
    if artifact_states and all(item == "approved" for item in artifact_states):
        professional = "approved"
    elif any(item == "changes_requested" for item in artifact_states):
        professional = "changes_requested"
    elif artifact_states:
        professional = "pending_review"
    else:
        professional = "not_ready"
    if claim_rows is not None:
        fact_counts = {}
        for row in claim_rows:
            fact_counts[row["fact_state"]] = fact_counts.get(row["fact_state"], 0) + 1
        fact_support = _fact_support(state, fact_counts)
    else:
        fact_counts = {"supported": len(supported)}
        if len(claims) > len(supported):
            fact_counts["unsupported"] = len(claims) - len(supported)
        fact_support = "supported" if claims and len(supported) == len(claims) else "partial" if supported else "unknown"
    channel_states = {entry.get("state") for entry in publishing}
    if "blocked" in channel_states:
        channel_access = "blocked"
    elif "pending" in channel_states:
        channel_access = "pending"
    elif "eligible" in channel_states:
        channel_access = "eligible"
    else:
        channel_access = "not_evaluated"
    drafts_state = "complete" if kinds == {"content", "website"} else "partial" if kinds else "missing"
    sampling_state = detail.get("state") or state.get("sampling_state") or "unknown"
    # A legacy plan without slot rows has no sample denominator to enforce; keep its old release path.
    legacy_scope = "planned" in detail and not detail.get("planned")
    sampling_complete = sampling_state in {"complete", "historical"} or legacy_scope
    if not sampling_complete:
        publishability = "not_publishable"
    elif fact_support == "conflicting":
        publishability = "not_publishable"
    elif channel_access == "blocked" or drafts_state == "missing":
        publishability = "not_publishable"
    elif (drafts_state == "complete" and professional == "approved"
          and fact_support == "supported" and channel_access == "eligible"):
        publishability = "publishable"
    else:
        publishability = "conditional"
    if state["provenance"] == "fixture":
        release = "research_only"
    elif not sampling_complete:
        release = "sampling_incomplete"
    elif not drafts["artifacts"]:
        release = "pending_evidence"
    elif drafts_state != "complete":
        release = "draft_incomplete"
    elif professional != "approved" or fact_support != "supported":
        release = "pending_professional_review"
    elif channel_access != "eligible":
        release = "approved_pending_channel"
    else:
        release = "ready_for_publication"
    return {
        "sampling": detail.get("state") or state.get("sampling_state") or "unknown",
        "sampling_detail": detail,
        "drafts": drafts_state,
        "verification": {
            "literal_anchor": literal,
            "fact_support": fact_support,
            "fact_counts": fact_counts,
            "professional_conclusion": ("approved" if professional == "approved" else "pending_review"),
        },
        "professional_review": professional,
        "channel_access": channel_access,
        "publishability": publishability,
        "release_state": release,
        "draft_access": "downloadable_pending_review",
        "state_meaning": ("draft_download_and_review" if release != "ready_for_publication"
                          else "approved_for_publication"),
    }


def build_delivery_graph(store: Store, actor: Actor, *, brand_scopes: tuple[BrandScope, ...] = (),
                         assessor=None, live_model: LiveSession | None = None, model_state: str = "rules_only",
                         retain_existing_on_failure: bool = False):
    """Build the shared, project-scoped workflow used by live delivery and archive replay."""
    graph = StateGraph(DeliveryState)

    def diagnose(state: DeliveryState) -> dict:
        analysis = delivery_analysis(store, actor, Ref(**state["scope"]), state["delivery_key"],
                                     state["research"], state["provenance"], brand_scopes)
        target = analysis["target"]
        registrations = _registered_channel_evidence(store, actor, target, analysis) if target else {}
        publishing = _publishing_channels(
            store, actor, analysis, now=datetime.fromisoformat(state["assessed_at"]), registrations=registrations,
        )
        grounded = bool(live_model and live_model.intent.get('knowledge_workflow'))
        plan = build_business_plan(analysis["business_findings"], target, publishing, state["scope"],
                                   state["research"], None if grounded else live_model, model_state)
        if retain_existing_on_failure and plan["generation"]["state"] in {"model_unavailable", "budget_limited", "needs_review"}:
            raise BusinessGenerationIncomplete("本次生成未完成，已保留上一份答复。")
        return {"analysis": analysis, "publishing": publishing, "business_plan": plan,
                "channel_bindings": [asdict(ref) for ref, _, _ in registrations.values() if ref]}

    def draft_and_check(state: DeliveryState) -> dict:
        analysis = state["analysis"]
        grounded = state['business_plan'].get('knowledge_workflow')
        if grounded is not None:
            analysis = {**analysis, 'grounded_strategies': grounded['strategies'],
                        'grounded_diagnoses': grounded['diagnoses']}
            if not grounded['strategies']:
                return {'drafts': {'artifacts': [], 'blockers': ['grounded_strategy_evidence']}}
        try:
            return {"drafts": _build_drafts(store, actor, state["delivery_key"], analysis, assessor, live_model)}
        except PartialGroundedDrafts as error:
            if retain_existing_on_failure:
                raise BusinessGenerationIncomplete('官网稿未完成，已保留上一份完整答复。') from error
            service = ArtifactService(store)
            completed = [service.stage_artifact(actor, request, draft) for request, draft in error.pending]
            check = assessor or (lambda claim: model_claim_review(live_model, claim, scope=error.scope))
            return {'drafts': _serialize_drafts(store, actor, service, completed,
                ['grounded_website_generation_incomplete', 'professional_review', 'channel_permissions'], check)}
        except (BudgetExceeded, HTTPError, OSError, RuntimeError, ValueError) as error:
            if not live_model:
                raise
            if retain_existing_on_failure:
                raise BusinessGenerationIncomplete("本次稿件生成未完成，已保留上一份答复。") from error
            if grounded is not None:
                return {'drafts': {'artifacts': [], 'blockers': ['grounded_content_generation_incomplete']}}
            drafts = _build_drafts(store, actor, state["delivery_key"], analysis, assessor)
            note = "本次模型稿件未生成，仍可查看按编辑规则拟写的待审内容。"
            return {"drafts": drafts, "business_plan": {**state["business_plan"], "draft_generation_failed": True,
                    "open_items": [*state["business_plan"]["open_items"], note]}}

    def assemble(state: DeliveryState) -> dict:
        analysis = state["analysis"]
        drafts = state["drafts"]
        target = analysis["target"]
        publishing = state["publishing"]
        members = {row.get("observation_id") for row in (state.get("sampling_detail") or {}).get("members", ())
                   if row.get("observation_id")}
        claim_rows = _claim_status(drafts, _current_review_findings(store, actor, drafts), members or None)
        status = _delivery_status(state, drafts, publishing, claim_rows)
        release = status["release_state"]
        report = {
            "schema_version": 1,
            "provenance": state["provenance"],
            "delivery_key": state["delivery_key"],
            "generation": live_model.model_id if live_model else "evidence_bound_editorial_rules",
            "release_state": release,
            "status": status,
            "snapshot": state["scope"],
            "diagnosis": {"ref": analysis["diagnosis"], **analysis["diagnosis_detail"]},
            "target": _public_target(analysis["target"]),
            "analysis": analysis["analysis"],
            "research": analysis["research"],
            "captured_sources": [{"url": public_reference_url(page["url"]), "role": page["role"], "evidence": page["evidence"]}
                                 for page in analysis["capture_pages"]],
            "publishing_channels": publishing,
            "tasks": analysis["strategies"],
            "artifacts": drafts["artifacts"],
            "claim_status": claim_rows,
            "metric_claims": _metric_claims(store, actor, Ref(**state["scope"]), analysis["target"],
                                             analysis["analysis"]),
            "blockers": drafts["blockers"],
        }
        state_label = "ready_for_review" if {item["kind"] for item in drafts["artifacts"]} == {"content", "website"} else "partial"
        sampling_detail = state.get("sampling_detail") or {}
        if "planned" in sampling_detail and sampling_detail["planned"] and sampling_detail.get("state") != "complete":
            state_label = "partial"
        report["business_delivery"] = finish_business_answer(
            state["business_plan"], drafts["artifacts"], publishing, sampling_detail, state_label,
        )
        return {"result": {
            "state": state_label,
            "source_type": analysis["source_type"], "snapshot": state["scope"],
            "diagnosis": analysis["diagnosis"], "strategies": analysis["strategies"],
            "artifacts": drafts["artifacts"], "publishing_channels": publishing,
            "blocked": drafts["blockers"], "report": report,
            "status": status,
            "_channel_bindings": state["channel_bindings"],
        }}

    def knowledge_strategy(state):
        if not live_model or not live_model.intent.get('knowledge_workflow'):
            return {}
        from geo_insight.agent.geo_strategy import run_geo_strategy
        grounded = run_geo_strategy(store, actor, live_model.run, state['analysis'], model=live_model)
        if retain_existing_on_failure and (grounded.get('errors') or not grounded['strategies']):
            raise BusinessGenerationIncomplete('本次专业策略未生成有效增量，已保留上一份答复。')
        tasks = persist_grounded_strategies(store, actor, state['analysis'], grounded)
        return {'business_plan': apply_grounded_plan(state['business_plan'], grounded),
                'analysis': {**state['analysis'], 'strategies': tasks}}

    graph.add_node("diagnosis_and_strategy", diagnose)
    graph.add_node('knowledge_grounded_strategy', knowledge_strategy)
    graph.add_node("draft_and_verify", draft_and_check)
    graph.add_node("assemble_report", assemble)
    graph.add_edge(START, "diagnosis_and_strategy")
    graph.add_edge("diagnosis_and_strategy", "knowledge_grounded_strategy")
    graph.add_edge('knowledge_grounded_strategy', 'draft_and_verify')
    graph.add_edge("draft_and_verify", "assemble_report")
    graph.add_edge("assemble_report", END)
    return graph.compile(checkpointer=False)


def run_collection_delivery(store: Store, actor: Actor, run: Ref, research: dict,
                            mode: Literal["fixture", "browser_live"], *,
                            sampling_state: str | None = None, assessed_at: datetime | None = None,
                            assessor=None, allow_model: bool = True, retain_existing_on_failure: bool = False) -> dict:
    require_project(actor, run.project_id)
    snapshot = Ref(**research["snapshot"])
    metric = MetricService(store).read_snapshot(actor, snapshot)
    expected_source = "fixture" if mode == "fixture" else "consumer_web"
    if (mode not in {"fixture", "browser_live"} or run.kind != "run" or run.revision != 1
        or metric["scope"].get("collection_run_id") != run.object_id or research["run_id"] != run.object_id
        or metric["scope"]["source_type"] != expected_source or RunService(store).research_snapshot(actor, run) != snapshot):
        raise ValueError("Delivery requires research and observations from the frozen collection run")
    live_model = None
    model_state = "rules_only"
    if allow_model and research.get("mode") == "deepseek_live":
        try:
            config = LiveModel.configured()
            live_model = config.session(store, actor, run) if config else None
        except (ValueError, PermissionError):
            live_model = None
        if live_model is None:
            model_state = "model_unavailable"
    return _run(store, actor, snapshot, run.object_id, mode, research, sampling_state=sampling_state,
                assessed_at=assessed_at, sampling_detail=_sampling_detail(store, run), assessor=assessor,
                live_model=live_model, model_state=model_state, retain_existing_on_failure=retain_existing_on_failure)


def run_historical_delivery(store: Store, actor: Actor, snapshot: Ref, research: dict | None = None, *,
                            brand_scopes: tuple[BrandScope, ...] = (), assessor=None) -> dict:
    """Replay the delivery graph over a historical consumer observation snapshot."""
    metric = MetricService(store).read_snapshot(actor, snapshot)
    if metric["scope"]["cohort"] != "formal" or metric["scope"].get("source_type", "consumer_web") != "consumer_web":
        raise ValueError("Historical replay requires a formal consumer observation snapshot")
    research = research if research is not None else {"stop_reason": "historical_replay", "gaps": [], "selected_tools": []}
    if research.get("snapshot") not in (None, asdict(snapshot)):
        raise ValueError("Historical research belongs to another observation snapshot")
    return _run(store, actor, snapshot, "archive-" + snapshot.object_id[:32], "historical_replay", research,
                brand_scopes, sampling_state="historical", assessor=assessor)


def _run(store: Store, actor: Actor, snapshot: Ref, key: str, provenance: DeliveryProvenance, research: dict,
         brand_scopes: tuple[BrandScope, ...] = (), *, sampling_state: str | None = None,
         assessed_at: datetime | None = None, sampling_detail: dict | None = None, assessor=None,
         live_model: LiveSession | None = None, model_state: str = "rules_only",
         retain_existing_on_failure: bool = False) -> dict:
    inputs = {"delivery_key": key, "scope": asdict(snapshot), "provenance": provenance, "research": research,
              "sampling_state": sampling_state or "unknown", "sampling_detail": sampling_detail or {},
              "assessed_at": (assessed_at or datetime.now(timezone.utc)).isoformat()}
    result = build_delivery_graph(store, actor, brand_scopes=brand_scopes, assessor=assessor,
                                  live_model=live_model, model_state=model_state,
                                  retain_existing_on_failure=retain_existing_on_failure).invoke(inputs)["result"]
    return json.loads(json.dumps(result, ensure_ascii=False))


def _public_target(target: dict | None) -> dict | None:
    if target is None:
        return None
    return {**target, "website": public_reference_url(target["website"]),
            "supporting_urls": [public_reference_url(url) for url in target["supporting_urls"]]}


def _channel_checks(evidence: dict) -> dict:
    checks = {}
    for name in CHANNEL_CHECKS:
        item = (evidence.get("checks") or {}).get(name)
        if not item:
            checks[name] = ChannelCheck("unknown")
            continue
        checks[name] = ChannelCheck(
            item["state"], Ref(**item["evidence"]) if item.get("evidence") else None,
            datetime.fromisoformat(item["checked_at"]) if item.get("checked_at") else None,
            datetime.fromisoformat(item["expires_at"]) if item.get("expires_at") else None,
            tuple(item.get("conditions", ())),
        )
    return checks


def _channel_fee(evidence: dict):
    item = evidence.get("fees")
    if not item:
        return None
    verification = ChannelCheck(
        item["verification"]["state"],
        Ref(**item["verification"]["evidence"]) if item["verification"].get("evidence") else None,
        datetime.fromisoformat(item["verification"]["checked_at"]) if item["verification"].get("checked_at") else None,
        datetime.fromisoformat(item["verification"]["expires_at"]) if item["verification"].get("expires_at") else None,
        tuple(item["verification"].get("conditions", ())),
    )
    return ChannelFee(item["kind"], item.get("currency"), item.get("minimum_minor"),
                      item.get("maximum_minor"), item.get("unit"), verification, item.get("scope"))


def _public_condition(value: str) -> str:
    return EMAIL.sub("[邮箱已隐藏]", public_condition(value))


def _public_detail(detail: dict) -> dict:
    projected = {**detail, "conditions": [_public_condition(condition) for condition in detail.get("conditions", ())]}
    if "currency" in projected:
        if projected["state"] != "confirmed":
            projected.update(kind="unknown", currency=None, minimum_minor=None, maximum_minor=None, unit=None)
        elif not re.fullmatch(r"[A-Z]{3}", projected["currency"] or ""):
            projected["currency"] = None
    if isinstance(projected.get("unit"), str):
        projected["unit"] = _public_condition(projected["unit"])
    return projected


def _registered_channel_evidence(store: Store, actor: Actor, target: dict, analysis: dict) -> dict:
    registry = ChannelRegistry(store)
    if target.get("ref"):
        return {request.channel_id: (ref, request, payload)
                for ref, request, payload in registry.for_target(actor, Ref(**target["ref"]))}
    # A reference-free view can replay the legacy registration contract.
    explicit = analysis.get("channel_evidence")
    if explicit:
        return {"official-website": (None, None, explicit)}
    registered = registry.latest(actor, "official-website")
    if registered is None:
        return {}
    ref, request, payload = registered
    target_host = (urlsplit(target.get("website") or "").hostname or "").lower().removeprefix("www.")
    scope = (urlsplit(payload.get("target_scope") or "").hostname
             or payload.get("target_scope") or "").lower().removeprefix("www.")
    return {"official-website": (ref, request, payload)} if scope == target_host else {}


def _publishing_channels(store: Store, actor: Actor, analysis: dict, *, now: datetime | None = None,
                         registrations: dict | None = None) -> list[dict]:
    service = ChannelService(store)
    at = now or datetime.now(timezone.utc)
    entries = []
    target = analysis["target"]
    if target:
        registered = registrations if registrations is not None else _registered_channel_evidence(store, actor, target, analysis)
        site = next((row for row in analysis["capture_pages"] if row["role"] == "verified_brand_website"), None)
        if site:
            steps = ("核对官网栏目、投稿规则与官方后台入口，并保存证据",
                     "向网站负责人确认可发栏目及发布账号角色",
                     "在后台录入通过复核的稿件、元信息和证据链接",
                     "核对预览，获授权后由栏目编辑发布")
            ref, request, evidence = registered.get("official-website", (None, None, {}))
            if request is None:
                request = ChannelAssessmentInput(
                    "official-website", site["url"], False, _channel_checks(evidence), _channel_fee(evidence), steps,
                    publisher_entry=evidence.get("publisher_entry"), platform=target["name"] + "官网",
                )
            else:
                request = replace(request, public_entry=site["url"], platform=target["name"] + "官网",
                                  process_steps=request.process_steps or steps)
            entries.append(_public_channel(service, actor, request, at, ref, evidence, "own_channel", [site["evidence"]]))
        for channel_id, (ref, request, evidence) in registered.items():
            if channel_id != "official-website" and evidence.get("channel_kind") == "third_party":
                entries.append(_public_channel(service, actor, request, at, ref, evidence, "third_party_submission", []))
    entries.extend(observed_channels(target=target, analysis=analysis["analysis"]))
    return entries


def _public_channel(service: ChannelService, actor: Actor, request: ChannelAssessmentInput, now: datetime,
                    ref: Ref | None, evidence: dict, role: str, site_evidence: list) -> dict:
    sources = evidence.get("verified_sources", {})
    assessment = service.assess_channel(actor, request, now, verified_path="publish_path" in sources)
    details = {name: _public_detail(detail) for name, detail in assessment.details.items()}
    path_ready = assessment.details["publish_path"]["state"] == "confirmed"
    path_source = sources.get("publish_path")
    public_path = path_ready and (path_source is None or bool(path_source.get("url")))
    rule_source = sources.get("official_rules", {}) if details["official_rules"]["state"] == "confirmed" else {}
    rule_url = rule_source.get("url") or ""
    rules_page = public_reference_url(rule_url)
    public_entry = public_reference_url(request.public_entry or "")
    if rule_url != rules_page:
        if public_entry == rules_page:
            public_entry = ""
        rules_page = ""
    publisher = public_reference_url(request.publisher_entry or "") if public_path else ""
    submission = request.submission_method if public_path and path_source else None
    conditions = list(dict.fromkeys(condition for detail in details.values() for condition in detail.get("conditions", ())))
    evidence_refs = [*site_evidence, *(detail["evidence"] for detail in details.values() if detail.get("evidence"))]
    own = role == "own_channel"
    return {
        "channel_id": request.channel_id, "channel_ref": asdict(ref) if ref else None,
        "platform": _public_condition(rule_source.get("issuer") if not own and rule_source else
                                      request.platform or request.channel_id),
        "channel_role": role, "public_entry": public_entry or None,
        "official_rules_page": rules_page or None,
        "official_rules_title": _public_condition(rule_source["title"]) if rule_source.get("title") else None,
        "publisher_entry": publisher or None, "publisher_entry_state": "verified" if publisher else "unknown",
        "submission_method": submission, "submission_method_state": "verified" if submission else "unknown",
        "state": assessment.state, "platform_state": assessment.platform_state, "project_state": assessment.project_state,
        "publish_candidate": True, "missing_checks": assessment.missing_checks, "denied_checks": assessment.denied_checks,
        "checks": details, "conditions": conditions, "fee_state": details["fees"]["state"], "fee": details["fees"],
        "account_requirement": "账号或投稿权限按核验状态执行",
        "owner_role": "网站/栏目负责人" if own else "项目投稿负责人",
        "prerequisites": ("官方规则与操作路径", "项目发布授权", "专业审核"),
        "blockers": [f"missing:{name}" for name in assessment.missing_checks]
                    + [f"denied:{name}" for name in assessment.denied_checks],
        "content_types": ("主题说明", "咨询准备指南") if own else ("专业实务稿",),
        "steps": tuple(_public_condition(step) for step in request.process_steps),
        "restrictions": tuple(_public_condition(item) for item in request.restrictions),
        "coverage": None, "evidence": evidence_refs,
        "recommendation_basis": "以已核验渠道证据和当前稿件审核结果为依据",
    }


def _questions(view: dict) -> list[ObservedQuestion]:
    seen, rows = set(), []
    for row in view["observations"]:
        if row["question_id"] in seen:
            continue
        seen.add(row["question_id"])
        rows.append(ObservedQuestion(row["question_id"], row["observation_id"], row["group"], row["intent"],
                                     row["evidence"]))
    return rows


def _mentions(view: dict, brand: str) -> list[dict]:
    entry = view["brand_analysis"].get(firm_key(brand)) or {}
    rows, seen = [], set()
    for item in entry.get("mentions_evidence", ()):
        key = (item["observation_id"], item["entity_name"])
        if key in seen:
            continue
        seen.add(key)
        rows.append({"name": item["entity_name"], "observation_id": item["observation_id"],
                     "evidence": item["original"]})
    return rows


def _limits(analysis: dict) -> list[str]:
    view = analysis["analysis"]
    limits = []
    unreviewed = {row["observation_id"] for row in view["observations"] if row["extraction_state"] != "approved"}
    if unreviewed:
        limits.append(f"本次有 {len(unreviewed)} 条观测的实体与推荐理由标注仍待审核，文章不据此推断平台结论。")
    group = view["sample_groups"]["recommendation"]
    limits.append(f"参考面板已检查 {len(group['panel_checked_members'])}/{group['sample_count']} 条推荐型观测，"
                  "未检查部分不视为零。")
    for gap in analysis["research"].get("gaps", ()):
        requirement = gap.get("requirement_id") if isinstance(gap, dict) else None
        if requirement:
            limits.append(f"仍存在证据缺口：{requirement}。")
    return limits


def _literal(claim: ClaimInput) -> SemanticCheck:
    if claim.evidence_anchor not in claim.statement:
        return SemanticCheck("unknown", "陈述未逐字引用来源锚点。", "deterministic_literal_verifier")
    return SemanticCheck("supported", "陈述逐字引用已登记来源的原文片段。", "deterministic_literal_verifier")


_NEWS_HINTS = ("news", "/article", "资讯", "新闻", "动态", "讲堂", "活动", "公告")
_SERVICE_HINTS = ("service", "practice", "业务", "领域")


def _source_page(pages: list[dict], website: str | None) -> dict | None:
    """Pick the captured page that best supports a service-page rewrite."""
    candidates = [page for page in pages if page["role"] == "verified_brand_website" and page.get("anchor")]
    if not candidates:
        return None
    return min(candidates, key=lambda page: _page_rank(page, website))


def _page_rank(page: dict, website: str | None) -> tuple:
    text = (page["url"] + " " + (page.get("anchor") or "")).lower()
    news_like = any(hint in text for hint in _NEWS_HINTS)
    service_like = any(hint in text for hint in _SERVICE_HINTS)
    return (news_like, not service_like, -int(page.get("focus_score") or 0),
            page["url"] != (website or ""), page["url"])


def _website_source(pages: list[dict], website: str | None) -> dict | None:
    """Prefer an official page that can support an internal-link rewrite."""
    candidates = [page for page in pages if page["role"] == "verified_brand_website" and page.get("anchor")
                  and any(_eligible_link(link, page["url"]) for link in page["fields"].get("internal_links", ()))]
    return min(candidates, key=lambda page: _page_rank(page, website)) if candidates else None


def grounded_website_source(analysis):
    diagnoses = {d['diagnosis_id']: d for d in analysis.get('grounded_diagnoses', [])}
    urls = {s['execution_target'] for s in analysis.get('grounded_strategies', [])
            if diagnoses.get(s['diagnosis_id'], {}).get('problem_type', '').startswith('website_')}
    return next((p for p in analysis['capture_pages'] if p['role'] == 'verified_brand_website' and p['url'] in urls), None)


def _build_drafts(store: Store, actor: Actor, key: str, analysis: dict, assessor=None,
                  live_model: LiveSession | None = None) -> dict:
    target = analysis["target"]
    grounded = analysis.get('grounded_strategies')
    content_strategies = [s for s in grounded or [] if s['execution_target'] == 'new_content']
    content_ref = Ref(**content_strategies[0]['ref']) if content_strategies else None
    source = _source_page(analysis["capture_pages"], target["website"]) if target else None
    if not target or not source:
        blockers = ["target_confirmation" if not target else "website_capture", "channel_permissions", "professional_review"]
        if not live_model:
            return {"artifacts": [], "blockers": [*blockers[:2], "reviewed_article_facts"]}
        observations = ObservationService(store)
        facts = []
        for index, row in enumerate(_questions(analysis["analysis"])[:3], start=1):
            item = observations.read(actor, Ref(actor.project_id, "observation", row.observation_id, 1))
            prompt = json.loads(observations.evidence.read_raw(actor, item.original))["exact_prompt"]
            facts.append(FactBinding(f"sample-{index}", f"本轮采样包含「{prompt}」。", item.original, prompt))
        selected = (analysis.get('target_selection') or {}).get('selected_candidate') or {}
        for index, record in enumerate(selected.get('public_evidence', [])[:2], start=1):
            anchor = record.get('service_excerpt')
            ref = Ref(**record['ref'])
            if anchor and anchor in __import__('html').unescape(EvidenceStore(store).read_raw(actor, ref).decode('utf-8', errors='replace')):
                facts.append(FactBinding(f'company-{index}', f"公开资料记载「{anchor}」。", ref, anchor))
        draft_key = analysis["snapshot"]["object_id"][:20] + "-industry"
        if grounded is not None and not content_strategies:
            return {'artifacts': [], 'blockers': ['verified_page_required_for_strategy']}
        text = generate_draft(live_model, "content", draft_key, tuple(facts), target=selected.get('name'),
                              strategies=content_strategies if grounded is not None else None)
        service = ArtifactService(store)
        strategy = content_ref or next((Ref(**task["ref"]) for task in analysis["strategies"] if task["task_id"].startswith("G")), None)
        draft = service.stage_artifact(actor, ArtifactRequest(key, "content", Ref(**analysis["diagnosis"]),
                                                              tuple(facts), strategy=strategy), text)
        return _serialize_drafts(store, actor, service, [draft], blockers,
                                 lambda claim: model_claim_review(live_model, claim, scope=draft_key))

    brand = target["name"]
    url = source["url"]
    ref = Ref(**source["evidence"])
    diagnosis = Ref(**analysis["diagnosis"])
    by_id = {task["task_id"]: Ref(**task["ref"]) for task in analysis["strategies"]}
    view = analysis["analysis"]
    questions = _questions(view)
    groups = sorted(view["intent_groups"],
                    key=lambda item: (item["group"] != "recommendation", -len(item["members"]), item["intent"]))
    intents = [item["intent"] for item in groups]
    if questions and questions[0].intent in intents:
        intents.remove(questions[0].intent)
        intents.insert(0, questions[0].intent)
    news_like = any(hint in (source["url"] + " " + source["anchor"]).lower() for hint in _NEWS_HINTS)
    facts_input = {"brand": brand, "questions": questions, "mentions": _mentions(view, brand),
                   "site_fields": source["fields"], "site_anchors": source["anchors"],
                   "site_evidence": source["evidence"], "intents": intents, "known_limits": _limits(analysis)}
    if news_like:
        facts_input["known_limits"] = [*facts_input["known_limits"],
                                       "本次归档页面以资讯页为主，官网改稿需补采对应服务页原件后再定稿。"]
    content, content_facts = compose_content_article(url=public_reference_url(source["url"]), **facts_input)
    draft_key = analysis["snapshot"]["object_id"][:16] + "-" + ref.object_id[:8]
    if live_model and (grounded is None or content_strategies):
        from geo_insight.delivery.live_content import reader_article_facts
        content_facts = reader_article_facts(content_facts, ref) if grounded is not None else content_facts[:4]
        content = generate_draft(live_model, "content", draft_key, content_facts, target=brand,
                                 strategies=content_strategies if grounded is not None else None)
        if grounded is not None:
            from geo_insight.delivery.live_content import bind_reader_claims
            content_facts=bind_reader_claims(content,content_facts)
    pending = [(ArtifactRequest(key, "content", diagnosis, content_facts, strategy=content_ref or by_id.get("M01")), content)] if grounded is None or content_strategies else []
    website_source = grounded_website_source(analysis) if grounded is not None else _website_source(analysis["capture_pages"], target["website"]) or source
    if website_source is None:
        service = ArtifactService(store)
        drafts = [service.stage_artifact(actor, request, draft) for request, draft in pending]
        return _serialize_drafts(store, actor, service, drafts, ['professional_review', 'channel_permissions'],
                                 assessor or (lambda claim: model_claim_review(live_model, claim, scope=draft_key)) if live_model else assessor or _literal)
    links = tuple(dict.fromkeys(link for link in website_source["fields"].get("internal_links", ())
                                if _eligible_link(link, website_source["url"])))[:5]
    blockers = ["channel_permissions", "professional_review"]
    if news_like:
        blockers.append("service_page_evidence_missing")
    if links and quotable_anchors(website_source["anchors"]):
        website, website_facts = compose_website_draft(
            brand=brand, page_url=website_source["url"], questions=questions,
            site_fields=website_source["fields"], site_anchors=website_source["anchors"],
            site_evidence=website_source["evidence"], intents=intents, internal_links=list(links),
        )
        if live_model:
            website_facts = website_facts[:4]
            fields = {name: values for name, values in website_source["fields"].items()
                      if name in {"title", "meta_description", "h1", "h2"}}
            fields['body'] = website_source['fields'].get('body', [])
            try:
                website = generate_draft(live_model, "website", draft_key, website_facts, target=brand,
                                         before=fields, links=links, strategies=[s for s in grounded if s['execution_target'] == website_source['url']] if grounded is not None else None)
                if grounded is not None:
                    from geo_insight.delivery.live_content import bind_reader_claims
                    website_facts=bind_reader_claims(website,website_facts)
            except (OSError, RuntimeError, ValueError):
                if grounded is None or not pending:
                    raise
                raise PartialGroundedDrafts(pending, draft_key)
        website_strategy = next((Ref(**s['ref']) for s in grounded or [] if s['execution_target'] == website_source['url']), None)
        pending.append((ArtifactRequest(key, "website", diagnosis, website_facts, website_source["url"],
                                        Ref(**website_source["evidence"]), website_strategy or by_id.get("M02")), website))
    elif not quotable_anchors(website_source["anchors"]):
        blockers.append("readable_site_text_missing")
    else:
        blockers.append("verified_internal_links")

    if live_model and assessor is None:
        assessor = lambda claim: model_claim_review(live_model, claim, scope=draft_key)
    service = ArtifactService(store)
    drafts = [service.stage_artifact(actor, request, draft) for request, draft in pending]
    result = _serialize_drafts(store, actor, service, drafts, blockers, assessor or _literal)
    for entry in result["artifacts"]:
        if entry["kind"] == "website":
            entry["page_url"] = public_reference_url(website_source["url"])
    return result


def _serialize_drafts(store, actor, service, drafts, blockers, assessor):
    output = []
    checks = ClaimService(store)
    for draft in drafts:
        verdicts = [checks.verify_claim(actor, ClaimInput(draft.ref, fact.fact_id, fact.statement, fact.statement,
                                                          fact.evidence, fact.anchor, "observation"), assessor)
                    for fact in draft.facts]
        text = asdict(draft.text)
        before = _safe_before(draft.before)
        entry = {"ref": asdict(draft.ref), "kind": draft.kind, "state": service.state(actor, draft.ref),
                 "claims": [asdict(verdict) for verdict in verdicts], "before": before, "review_id": draft.review_id,
                 "review_sha256": draft.review_sha256, "evidence": [asdict(fact) for fact in draft.facts],
                 "proposed": {**text, "meta": text["summary"]}}
        if draft.kind == "website":
            entry["prototype"] = {"html": isolated_preview({"before": before, "text": text}, case_disclaimer=""),
                                  "csp": PREVIEW_CSP}
        output.append(entry)
    return {"artifacts": output, "blockers": blockers}



def _safe_before(before: dict | None) -> dict | None:
    if before is None:
        return None
    return {field: tuple(redact_reference_urls(value) for value in values) for field, values in before.items()}


def _eligible_link(link: str, source: str) -> bool:
    try:
        point, page = urlsplit(link), urlsplit(source)
        return (point.scheme == "https" and bool(point.hostname) and point.username is None and point.password is None
                and point.hostname.removeprefix("www.") == (page.hostname or "").removeprefix("www.")
                and not point.query and not point.fragment and point.path != page.path)
    except ValueError:
        return False
