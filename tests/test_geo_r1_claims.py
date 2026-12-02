from dataclasses import asdict
import json

import pytest

from geo_insight.agent.public_sources import record_public_snapshot
from geo_insight.analytics.extraction import (
    ExtractionCandidate, ExtractionReview, ExtractionService, MentionCandidate,
)
from geo_insight.analytics.metrics import MetricQuery, MetricService
from geo_insight.casework.acceptance import CaseService
from geo_insight.core.access import Actor, Ref, Role
from geo_insight.core.store import open_store
from geo_insight.delivery.artifacts import review_id
from geo_insight.delivery.graph import run_collection_delivery
from geo_insight.delivery.report_revisions import DeliveryRevisionService
from geo_insight.delivery.reviews import FactReview, ReviewCommand, ReviewService
from geo_insight.knowledge.claims import SemanticCheck
from geo_insight.observations.imports import ImportBatch, ImportRecord, ObservationService
from geo_insight.security.egress import PublicSnapshot
from test_delivery_revisions import _confirmed
from test_imports import make_obs, project, raw
from test_web_delivery_flow import NAME, URL

PROMPT = "成都离婚律师推荐"


def _seed_claim_run(project, *, kinds=("firm",), entity_kind=None):
    store, actor, questions = project
    observation = make_obs("claim-sample", answer=f"{NAME}是候选。")
    observation["source_type"] = "consumer_web"
    imported = ObservationService(store).import_batch(
        actor, ImportBatch("claim-run", questions, "formal", (ImportRecord(raw(observation)),)),
    ).observations[0]
    with store.transaction() as con:
        con.execute("INSERT INTO runs(project_id, run_id, snapshot, policy, policy_digest, overrun) "
                    "VALUES (?, ?, ?, ?, ?, 0)",
                    (actor.project_id, "run-1", json.dumps(asdict(questions)), "{}", "0" * 64))
        con.execute("INSERT INTO collection_runs(project_id, run_id, plan, mode, state) VALUES (?, ?, ?, ?, ?)",
                    (actor.project_id, "run-1", json.dumps({"question_set": asdict(questions)}),
                     "browser_live", "complete"))
        con.execute("INSERT INTO collection_slots(project_id, run_id, slot_id, position, state, intent_at, "
                    "observation_id) VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (actor.project_id, "run-1", "claim-slot-1", 1, "imported",
                     observation["captured_at"], imported.object_id))
    extraction = ExtractionService(store)
    draft = extraction.stage_extraction(
        actor, imported,
        ExtractionCandidate(tuple(MentionCandidate(NAME, kind, f"{NAME}是候选。", "recommended") for kind in kinds)),
    )
    extraction.review_extraction(Actor(actor.project_id, "fixture-reviewer", Role.REVIEWER), draft,
                                 ExtractionReview("approve", "controlled review"))
    snapshot = MetricService(store).compute_metrics(actor, MetricQuery(
        questions, "formal", "快速", collection_run_id="run-1", source_type="consumer_web",
    )).ref
    research = {"run_id": "run-1", "snapshot": asdict(snapshot), "stop_reason": "enough_evidence",
                "gaps": [], "selected_tools": []}
    with store.transaction() as con:
        con.execute("INSERT INTO collection_research (project_id, run_id, metric_id, result) VALUES (?, ?, ?, ?)",
                    (actor.project_id, "run-1", snapshot.object_id, json.dumps(research)))
    record_public_snapshot(store, actor, PublicSnapshot(
        URL, URL,
        ('<title>测试机构服务说明</title><h1>家事服务说明</h1>'
         '<p>提供婚姻家事法律咨询与资料准备说明。</p>').encode(),
        "text/html", 200, (),
    ))
    run = Ref(actor.project_id, "run", "run-1", 1)
    target = CaseService(store).confirm_run_target(actor, "run-1", NAME, URL, entity_kind=entity_kind)
    return store, actor, run, snapshot, target


def test_legacy_law_firm_target_never_uses_a_same_name_brand_entity(project):
    store, actor, run, snapshot, target = _seed_claim_run(project, kinds=("brand",))
    research = {"run_id": "run-1", "snapshot": asdict(snapshot), "stop_reason": "enough_evidence",
                "gaps": [], "selected_tools": []}
    result = run_collection_delivery(store, actor, run, research, "browser_live")
    claim = result["report"]["metric_claims"][0]
    assert claim["fact_state"] == "unknown" and claim["value"] is None
    assert claim["reason"] == "entity_missing"
    assert claim["denominator_members"]


def test_confirmed_brand_target_resolves_only_its_own_entity_type(project):
    store, actor, run, snapshot, target = _seed_claim_run(project, kinds=("firm", "brand"), entity_kind="brand")
    research = {"run_id": "run-1", "snapshot": asdict(snapshot), "stop_reason": "enough_evidence",
                "gaps": [], "selected_tools": []}
    result = run_collection_delivery(store, actor, run, research, "browser_live")
    claim = result["report"]["metric_claims"][0]
    assert claim["entity_kind"] == "brand" and claim["fact_state"] == "supported"
    assert claim["value"] == 1.0


def test_firm_target_uses_the_firm_entity_when_both_types_exist(project):
    store, actor, run, snapshot, target = _seed_claim_run(project, kinds=("firm", "brand"))
    research = {"run_id": "run-1", "snapshot": asdict(snapshot), "stop_reason": "enough_evidence",
                "gaps": [], "selected_tools": []}
    result = run_collection_delivery(store, actor, run, research, "browser_live")
    claim = result["report"]["metric_claims"][0]
    assert claim["entity_kind"] == "firm" and claim["fact_state"] == "supported"


def test_current_changes_requested_findings_replace_support(project, monkeypatch):
    from geo_insight.delivery import report_revisions as module

    store, actor, run, snapshot, target = _confirmed(project)
    generate = module.run_collection_delivery

    def controlled(*args, **kwargs):
        return generate(*args, assessor=lambda claim: SemanticCheck("supported", "受控核验", "controlled"), **kwargs)

    monkeypatch.setattr(module, "run_collection_delivery", controlled)
    revisions = module.DeliveryRevisionService(store)
    first = revisions.refresh(actor, run)
    assert first["state"] == "ready_for_review"
    assert all(row["fact_state"] == "supported" for row in first["report"]["claim_status"])

    artifact = Ref(**first["artifacts"][0]["ref"])
    rows = [row for row in first["report"]["claim_status"]
            if row["artifact"] == asdict(artifact)]
    assert rows
    findings = tuple(
        FactReview(row["claim_id"], Ref(**row["evidence"]),
                   "conflicting" if index == 0 else "supported", "professional review")
        for index, row in enumerate(rows)
    )
    reviewer = Actor(actor.project_id, "fixture-reviewer", Role.REVIEWER)
    ReviewService(store).submit_review(reviewer, ReviewCommand(
        artifact, review_id(artifact), "r1-changes", "changes_requested", findings, "one fact conflicts",
    ))

    second = revisions.refresh(actor, run)
    assert second["revision"] == first["revision"] + 1
    conflict = next(row for row in second["report"]["claim_status"]
                    if row["claim_id"] == findings[0].fact_id and row["artifact"] == asdict(artifact))
    assert conflict["fact_state"] == "conflicting" and conflict["review_ref"]
    assert conflict["review_state"] == "changes_requested"
    assert second["report"]["status"]["verification"]["fact_support"] == "conflicting"
    assert second["report"]["status"]["publishability"] == "not_publishable"
    assert second["report"]["status"]["professional_review"] == "changes_requested"
    historical = revisions.read(actor, run, first["revision"]).payload["report"]["claim_status"]
    assert all(row["fact_state"] == "supported" for row in historical)


def test_stale_review_checksum_or_evidence_never_supplies_support(project):
    from geo_insight.delivery.graph import _claim_status

    drafts = {"artifacts": [{
        "ref": {"project_id": "case", "kind": "artifact", "object_id": "a", "revision": 2},
        "kind": "content", "state": "changes_requested",
        "evidence": [{"fact_id": "F1"}],
        "claims": [{"claim_id": "F1", "structural_ok": True, "semantic_state": "partial",
                    "assessor": "reviewer", "reason": "unreviewed",
                    "evidence": {"project_id": "case", "kind": "observation", "object_id": "o1", "revision": 1}}],
    }]}
    stale = {("a", 1, "F1"): {"state": "supported", "evidence": {"project_id": "case", "kind": "observation",
                                                                "object_id": "o1", "revision": 1}}}
    assert _claim_status(drafts, stale)[0]["fact_state"] == "partial"
    wrong_evidence = {("a", 2, "F1"): {"state": "supported", "evidence": {"project_id": "case",
                                                                          "kind": "observation",
                                                                          "object_id": "o2", "revision": 1}}}
    assert _claim_status(drafts, wrong_evidence)[0]["fact_state"] == "partial"
