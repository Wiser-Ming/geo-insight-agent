from dataclasses import replace
from hashlib import sha256
import json

import pytest

from geo_insight.core.access import Ref, Role
from geo_insight.security.egress import PublicSnapshot
from geo_insight.security.egress import HttpReply, PublicReader
from test_bootstrap import implementation
from test_imports import project


def test_site_not_checked_is_distinct_from_confirmed_gap(project):
    audit = implementation("casework.site_audit")
    _, actor, _ = project
    scope = audit.SiteScope(actor.project_id, "fixture firm", frozenset({"example.invalid"}),
                           ("https://example.invalid/a","https://example.invalid/b"))
    fixture = PublicSnapshot(scope.urls[0], scope.urls[0],
        b'<html><title>Case example</title><h1>Client page</h1><a href="/more">More</a></html>',
        "text/html", 200, ())
    actual = audit.audit_site(actor,scope,[fixture])
    assert actual.pages[0].checks["title"].values == ("Case example",)
    assert actual.pages[0].checks["h2"].state == "checked_not_found"
    assert actual.pages[0].checks["sitemap"].state == "not_checked"
    assert actual.pages[1].checks["title"].state == "not_checked"


def test_scoped_live_site_audit_persists_evidence_and_keeps_failed_page_unknown(project):
    from geo_insight.evidence.store import EvidenceStore
    audit = implementation("casework.site_audit")
    budgets = implementation("agent.budgets")
    store, actor, frozen = project
    scope = audit.SiteScope(actor.project_id, "fixture firm", frozenset({"public.example"}),
                            ("https://public.example/service", "https://public.example/missing"))
    content = b"<html><title>fixture firm</title><h1>Family law</h1></html>"

    def transport(target, timeout, limit):
        if target.path == "/missing":
            return HttpReply(404, {"content-type": "text/html"}, b"")
        return HttpReply(200, {"content-type": "text/html"}, content)

    reader = PublicReader(lambda *_: ("93.184.216.34",), transport)
    result = audit.collect_site(store, actor, frozen, scope, reader, budgets.BudgetPolicy())
    first, missing = result.audit.pages
    assert first.checks["title"].values == ("fixture firm",)
    assert EvidenceStore(store).read_raw(actor, result.evidence[scope.urls[0]]) == content
    assert missing.checks["title"].state == "not_checked"
    assert result.failures == {scope.urls[1]: "unavailable_or_out_of_scope"}


def test_public_site_capture_import_checks_digest_and_preserves_observed_time(project, tmp_path):
    from geo_insight.evidence.store import EvidenceStore
    audit = implementation("casework.site_audit")
    store, actor, _ = project
    scope = audit.SiteScope(actor.project_id, "fixture firm", frozenset({"public.example"}),
                            ("https://public.example/service",))
    body = b"<title>Local website fixture</title>"
    (tmp_path / "page.html").write_bytes(body)
    manifest = {"name": "page", "url": scope.urls[0], "status": 200, "media_type": "text/html",
                "captured_at": "2026-11-29T00:00:00+08:00", "sha256": "0" * 64, "bytes": len(body)}
    log = tmp_path / "capture.jsonl"
    log.write_text(json.dumps(manifest), encoding="utf-8")
    with pytest.raises(ValueError, match="digest"):
        audit.import_site_capture(store, actor, scope, tmp_path)
    log.write_text(json.dumps({**manifest, "sha256": sha256(body).hexdigest()}), encoding="utf-8")
    result = audit.import_site_capture(store, actor, scope, tmp_path)
    assert result.run is None
    assert EvidenceStore(store).read_raw(actor, result.evidence[scope.urls[0]]) == body
    assert result.captured_at[scope.urls[0]] == manifest["captured_at"]


def test_diagnosis_requires_relevant_current_evidence(project):
    diagnosis = implementation("casework.diagnosis")
    extractor = implementation("analytics.metrics")
    store, actor, frozen = project
    metrics = extractor.MetricService(store).compute_metrics(actor, extractor.MetricQuery(frozen,"exploratory","快速"))
    service = diagnosis.DiagnosisService(store)
    claim = diagnosis.Claim("c1","有待核验的主题差距","gap",(metrics.ref,))
    input = diagnosis.DiagnosisInput(metrics.ref, (claim,), mode="industry")
    irrelevant = diagnosis.ClaimVerdict("c1",(metrics.ref,),False,"reviewer","source unrelated")
    result = service.build_diagnosis(actor,input,[irrelevant])
    assert service.read(actor,result)["claims"][0]["state"]=="pending_verification"
    foreign = replace(metrics.ref, project_id="other")
    with pytest.raises(PermissionError):
        service.build_diagnosis(actor,replace(input,claims=(replace(claim,evidence_refs=(foreign,)),)),[])


def test_competitor_comparison_is_scoped(project):
    d = implementation("casework.diagnosis")
    m = implementation("analytics.metrics")
    store, actor, frozen = project
    metrics = m.MetricService(store)
    a = metrics.compute_metrics(actor,m.MetricQuery(frozen,"exploratory","快速"))
    b = metrics.compute_metrics(actor,m.MetricQuery(frozen,"exploratory","专家"))
    service = d.DiagnosisService(store)
    item = d.DiagnosisInput(a.ref, (), mode="industry", comparison=b.ref)
    result = service.build_diagnosis(actor,item,[])
    assert service.read(actor,result)["comparison_status"]=="not_comparable"
    with pytest.raises(ValueError,match="target"):
        service.build_diagnosis(actor,replace(item,mode="brand"),[])


def test_review_cannot_approve_a_claim_using_unrelated_metric_snapshot(project):
    d = implementation("casework.diagnosis")
    m = implementation("analytics.metrics")
    store, actor, frozen = project
    metrics = m.MetricService(store)
    scope = metrics.compute_metrics(actor, m.MetricQuery(frozen, "exploratory", "快速"))
    other = metrics.compute_metrics(actor, m.MetricQuery(frozen, "exploratory", "专家"))
    reviewer = replace(actor, role=Role.REVIEWER, actor_id="case-reviewer")
    claim = d.Claim("one", "In-scope observation", "observation", (other.ref,))
    review = d.ClaimVerdict("one", (other.ref,), True, reviewer.actor_id, "review note")
    service = d.DiagnosisService(store)
    request = d.DiagnosisInput(scope.ref, (claim,), "industry")
    result = service.build_diagnosis(reviewer, request, [review])
    assert service.read(reviewer, result)["claims"][0]["state"] == "pending_verification"
    with pytest.raises(ValueError, match="duplicate"):
        service.build_diagnosis(reviewer, request, [review, replace(review, relevant_and_sufficient=False)])
