from dataclasses import asdict
from hashlib import sha256
import json

import pytest

from geo_insight.analytics.entities import brand_key, firm_key
from geo_insight.core.access import Ref
from geo_insight.delivery.graph import _claim_status, _delivery_status, _metric_claims, run_collection_delivery
from geo_insight.knowledge.claims import SemanticCheck
from test_delivery_revisions import _confirmed
from test_imports import project  # noqa: F401 - re-exported pytest fixture
from test_web_delivery_flow import NAME

TARGET = {"name": NAME}


def _payload(entities, *, denominator=("o1", "o2"), knowledge=()):
    return {
        "scope": {"collection_run_id": "run-1", "source_type": "consumer_web",
                  "question_set": {"project_id": "case", "kind": "question_set", "object_id": "sampling",
                                   "revision": 1}},
        "denominator_members": list(denominator), "knowledge_members": list(knowledge),
        "unknown_members": [], "entities": entities,
    }


def _rate(**fields):
    base = {"name": NAME, "kind": "firm", "mention": {}, "recommendation": {
        "state": "calculated", "numerator_members": ["o1"], "denominator_members": ["o1", "o2"],
        "unknown_members": [], "value": 0.5, "preview_value": None}}
    base["recommendation"].update(fields)
    return base


def _store(project, payload):
    store, actor, _ = project
    metric_id = sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()
    with store.transaction() as con:
        con.execute("INSERT INTO metric_snapshots (project_id, metric_id, payload) VALUES (?, ?, ?)",
                    (actor.project_id, metric_id, json.dumps(payload)))
    return store, actor, Ref(actor.project_id, "metrics", metric_id, 1)


@pytest.mark.parametrize(("rate_fields", "reason"), [
    ({"state": "pending_review", "value": None, "unknown_members": ["o1"]}, "rate_not_calculated"),
    ({"denominator_members": [], "numerator_members": [], "value": None}, "empty_denominator"),
    ({"numerator_members": ["o1", "o1"]}, "duplicate_members"),
    ({"numerator_members": ["o1", "o2"]}, "value_mismatch"),
    ({"value": None}, "value_missing"),
    ({"value": 1.5}, "value_out_of_range"),
    ({"denominator_members": ["o1", "outside"]}, "members_outside_snapshot"),
    ({"numerator_members": ["o9"]}, "numerator_outside_denominator"),
])
def test_metric_claim_rejects_inconsistent_snapshot_rates(project, rate_fields, reason):
    store, actor, snapshot = _store(project, _payload({firm_key(NAME): _rate(**rate_fields)}))
    claim = _metric_claims(store, actor, snapshot, TARGET, {})[0]
    assert claim["fact_state"] == "unknown" and claim["value"] is None
    assert claim["reason"] == reason


def test_metric_claim_uses_only_the_confirmed_entity_type(project):
    entities = {firm_key(NAME): _rate(), brand_key(NAME): {**_rate(), "kind": "brand"}}
    store, actor, snapshot = _store(project, _payload(entities))
    legacy = _metric_claims(store, actor, snapshot, TARGET, {})[0]
    assert legacy["entity_kind"] == "firm" and legacy["fact_state"] == "supported"
    brand = _metric_claims(store, actor, snapshot, {**TARGET, "entity_kind": "brand"}, {})[0]
    assert brand["entity_kind"] == "brand" and brand["fact_state"] == "supported"
    mismatched = _metric_claims(store, actor, snapshot,
                                {**TARGET, "entity_key": brand_key(NAME), "entity_kind": "firm"}, {})[0]
    assert mismatched["fact_state"] == "unknown" and mismatched["reason"] == "entity_kind_mismatch"


def test_metric_claim_requires_the_canonical_entity_key(project):
    store, actor, snapshot = _store(project, _payload({"firm:someone-else": _rate()}))
    claim = _metric_claims(store, actor, snapshot, TARGET, {})[0]
    assert claim["fact_state"] == "unknown" and claim["value"] is None
    assert claim["reason"] == "entity_missing"
    assert claim["denominator_members"] == ("o1", "o2")


def test_metric_claim_cross_checks_and_never_repairs_the_view(project):
    store, actor, snapshot = _store(project, _payload({firm_key(NAME): _rate()}))
    view = {"brand_analysis": {firm_key(NAME): {"entity_key": firm_key(NAME), "name": NAME, "recommendation": {
        "state": "calculated", "numerator_members": ["o1"], "denominator_members": ["o1", "o2"],
        "unknown_members": [], "value": 0.75}}}}
    claim = _metric_claims(store, actor, snapshot, TARGET, view)[0]
    assert claim["fact_state"] == "unknown" and claim["value"] is None
    assert claim["reason"] == "view_mismatch"


def test_metric_claim_marks_other_project_snapshot_as_missing(project):
    store, actor, _ = _store(project, _payload({firm_key(NAME): _rate()}))
    with pytest.raises(PermissionError, match="Project access denied"):
        _metric_claims(store, actor, Ref("other", "metrics", "x", 1), TARGET, {})


def test_fact_summary_supports_reviewed_claims_while_professional_review_pends(project):
    from geo_insight.collection.scheduler import CollectionService

    store, actor, run, snapshot, target = _confirmed(project)
    detail = CollectionService(store).status(actor, run)
    result = run_collection_delivery(store, actor, run, detail["research"], "browser_live",
                                     assessor=lambda claim: SemanticCheck("supported", "受控核验", "controlled"))
    status = result["report"]["status"]
    assert status["professional_review"] == "pending_review"
    assert status["verification"]["fact_support"] == "supported"
    assert set(status["verification"]["fact_counts"]) == {"supported"}
    assert status["publishability"] == "conditional"
    assert result["report"]["release_state"] == "pending_professional_review"
    assert all(row["fact_state"] == "supported" for row in result["report"]["claim_status"])


def test_out_of_scope_observation_never_becomes_support():
    drafts = {"artifacts": [{
        "ref": {"project_id": "case", "kind": "artifact", "object_id": "a", "revision": 1},
        "kind": "content",
        "evidence": [{"fact_id": "F1"}, {"fact_id": "F2"}],
        "claims": [
            {"claim_id": "F1", "structural_ok": True, "semantic_state": "supported", "assessor": "reviewer",
             "evidence": {"project_id": "case", "kind": "observation", "object_id": "inside", "revision": 1}},
            {"claim_id": "F2", "structural_ok": True, "semantic_state": "supported", "assessor": "reviewer",
             "evidence": {"project_id": "case", "kind": "observation", "object_id": "outside", "revision": 1}},
        ],
    }]}
    rows = {row["claim_id"]: row for row in _claim_status(drafts, None, {"inside"})}
    assert rows["F1"]["fact_state"] == "supported" and rows["F1"]["scope_state"] == "in_scope"
    assert rows["F2"]["fact_state"] == "out_of_scope" and rows["F2"]["scope_state"] == "out_of_scope"
    status = _delivery_status({"sampling_state": "complete", "provenance": "browser_live", "sampling_detail": {}},
                              drafts, [{"state": "eligible"}], list(rows.values()))
    assert status["verification"]["fact_support"] == "partial"
    assert status["verification"]["fact_counts"] == {"supported": 1, "out_of_scope": 1}


def test_review_finding_must_match_its_evidence_reference():
    evidence = {"project_id": "case", "kind": "observation", "object_id": "inside", "revision": 1}
    drafts = {"artifacts": [{
        "ref": {"project_id": "case", "kind": "artifact", "object_id": "a", "revision": 1},
        "kind": "content", "state": "approved",
        "evidence": [{"fact_id": "F1"}],
        "claims": [{"claim_id": "F1", "structural_ok": True, "semantic_state": "partial",
                    "assessor": "reviewer", "reason": "half", "evidence": evidence}],
    }]}
    foreign = {("a", 1, "F1"): {"state": "supported", "reason": "other",
                                "evidence": {**evidence, "object_id": "elsewhere"},
                                "review_ref": {"project_id": "case", "kind": "artifact_review",
                                               "object_id": "r", "revision": 1}}}
    ignored = _claim_status(drafts, foreign)[0]
    assert ignored["fact_state"] == "partial" and ignored["review_ref"] is None

    matched = {("a", 1, "F1"): {"state": "supported", "reason": "reviewed",
                                "evidence": evidence,
                                "review_ref": {"project_id": "case", "kind": "artifact_review",
                                               "object_id": "r", "revision": 1}}}
    applied = _claim_status(drafts, matched)[0]
    assert applied["fact_state"] == "supported" and applied["assessor"] == "professional_review"


def test_conflicting_claims_cannot_pass_the_publish_gate():
    approved = {"artifacts": [
        {"kind": "content", "state": "approved", "claims": []},
        {"kind": "website", "state": "approved", "claims": []},
    ]}
    rows = [
        {"fact_state": "supported", "anchor_state": "verified"},
        {"fact_state": "conflicting", "anchor_state": "verified"},
    ]
    status = _delivery_status({"sampling_state": "complete", "provenance": "browser_live", "sampling_detail": {}},
                              approved, [{"state": "eligible"}], rows)
    assert status["verification"]["fact_support"] == "conflicting"
    assert status["publishability"] == "not_publishable"
    assert status["release_state"] == "pending_professional_review"
