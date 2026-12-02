import pytest

from geo_insight.analytics.comparison import BrandScope, comparison_report
from geo_insight.analytics.entities import firm_key
from geo_insight.analytics.extraction import ExtractionCandidate, ExtractionService, MentionCandidate
from geo_insight.analytics.metrics import MetricQuery, MetricService
from geo_insight.agent.public_sources import record_public_snapshot
from geo_insight.casework.questions import Q01_PROMPT, Question, QuestionService, SamplingConditions
from geo_insight.observations.imports import ImportBatch, ImportRecord, ObservationService
from geo_insight.security.egress import PublicSnapshot
from test_imports import project, raw
from test_metrics_lineage import add, approve


def test_partial_inline_keeps_panel_coverage_and_inline_unknown(project):
    store, actor, questions = project
    panel_url = "https://example.org/panel"
    partial_url = "https://partial.example.org/cited"
    inline_url = "https://example.org/inline"
    add(project, "partial", "Source [1]", supplement={
        "observation_id": "partial", "evidence_revision": 1, "visible_citation_state": "panel_and_inline_observed",
        "panel_state": "observed", "inline_state": "unknown",
        "panel_references": [{"ordinal": 2, "title": "Panel", "url": panel_url}],
        "inline_markers": [{"text": "[1]", "start": 7, "end": 10, "url": partial_url, "panel_ordinal": None}],
    })
    add(project, "reverse", "Source [2]", supplement={
        "observation_id": "reverse", "evidence_revision": 1, "visible_citation_state": "unknown",
        "panel_state": "unknown", "inline_state": "observed",
        "panel_references": [{"ordinal": 1, "title": "Only partially read", "url": "https://unknown.example.org/page"}],
        "inline_markers": [{"text": "[2]", "start": 7, "end": 10, "url": inline_url, "panel_ordinal": None}],
    })
    add(project, "absent", "No panel.", supplement={
        "observation_id": "absent", "evidence_revision": 1, "visible_citation_state": "unknown",
        "panel_state": "not_displayed", "inline_state": "unknown", "panel_references": [], "inline_markers": [],
    })
    metrics = MetricService(store).compute_metrics(actor, MetricQuery(questions, "exploratory", "快速"))
    assert metrics.panel_checked_members == ("absent", "partial")
    assert metrics.inline_checked_members == ("reverse",)
    assert metrics.pages[panel_url].panel.numerator_members == ("partial",)
    assert metrics.pages[inline_url].inline.numerator_members == ("reverse",)
    assert metrics.domains["example.org"].inline.unknown_members == ("absent", "partial")
    assert partial_url not in metrics.pages
    report = comparison_report(store, actor, metrics.ref)
    partial = next(item for item in report["observations"] if item["observation_id"] == "partial")
    assert partial["inline_state"] == "unknown"
    assert partial["inline"][0]["url"] == partial_url
    assert partial["inline"][0]["text"] == "[1]"


def test_reference_snapshot_reads_its_pinned_revision(project):
    store, actor, questions = project
    query = MetricQuery(questions, "exploratory", "快速")
    metrics = MetricService(store)
    observations = ObservationService(store)
    ref = add(project, "captured", "Stored answer", supplement={
        "observation_id": "captured", "evidence_revision": 1, "visible_citation_state": "unknown",
    })
    original = observations.evidence.read_raw(actor, observations.read(actor, ref).original)
    first = metrics.compute_metrics(actor, query)
    for revision, host in [(2, "example.org"), (3, "example.net")]:
        supplement = {"observation_id": "captured", "evidence_revision": revision,
                      "visible_citation_state": "panel_observed", "panel_state": "observed", "inline_state": "unknown",
                      "panel_references": [{"ordinal": 1, "title": "Reference", "url": f"https://{host}/page"}]}
        observations.import_batch(actor, ImportBatch(f"rev-{revision}", questions, "exploratory", (
            ImportRecord(original, raw(supplement)),
        )))
    pinned = metrics.compute_metrics(actor, query, reference_revisions={"captured": 2})
    assert pinned.ref != first.ref
    assert pinned.ref != metrics.compute_metrics(actor, query).ref
    assert pinned.ref == metrics.compute_metrics(actor, query, reference_revisions={"captured": 2}).ref
    assert list(pinned.domains) == ["example.org"]
    old_row = comparison_report(store, actor, first.ref)["observations"][0]
    new_row = comparison_report(store, actor, pinned.ref)["observations"][0]
    assert old_row["panel"] == []
    assert new_row["panel"][0]["url"] == "https://example.org/page"
    assert new_row["reference_evidence"]["object_id"] == observations.effective_reference_view(actor, ref, 2).original.object_id
    with pytest.raises(ValueError, match="metric scope"):
        metrics.compute_metrics(actor, query, reference_revisions={"other": 2})
    with pytest.raises(LookupError, match="revision"):
        metrics.compute_metrics(actor, query, reference_revisions={"captured": 5})


def test_brand_intent_support_keeps_pending_reasons_and_knowledge_separate(project):
    store, actor, _ = project
    questions = QuestionService(store).freeze_questions(actor, [
        Question("Q01", Q01_PROMPT, "recommendation", "选律师"),
        Question("Q02", "办理流程是什么？", "knowledge", "程序知识"),
    ], SamplingConditions("豆包", "快速", "Asia/Shanghai", 2))
    case = store, actor, questions
    reason = "甲事务所介绍家事服务。"
    supplement = {
        "observation_id": "hit", "evidence_revision": 1,
        "visible_citation_state": "panel_and_inline_observed",
        "panel_references": [{"ordinal": 1, "url": "https://www.example.invalid/service?a=1"}],
        "inline_markers": [{"panel_ordinal": 1, "answer_section": reason}],
    }
    hit = add(case, "hit", reason, supplement=supplement)
    approve(case, hit, [MentionCandidate("甲事务所", "firm", reason, "recommended",
                                       reason=reason, reason_reference_ordinals=(1,))])
    pending = add(case, "pending", "推荐甲所。")
    ExtractionService(store).stage_extraction(actor, pending, ExtractionCandidate((
        MentionCandidate("甲所", "firm", "推荐甲所。", "recommended", reason="推荐甲所。"),
    ), "partial"))
    add(case, "knowledge", "可向甲事务所查询。", prompt="办理流程是什么？")
    add(case, "knowledge-2", "可查看公开信息。", prompt="办理流程是什么？")
    site = record_public_snapshot(store, actor, PublicSnapshot("https://example.invalid/", "https://example.invalid/",
                                                             b"Test site", "text/plain", 200, ()))
    snapshot = MetricService(store).compute_metrics(actor, MetricQuery(questions, "exploratory", "快速")).ref
    report = comparison_report(store, actor, snapshot, brand_scopes=(
        BrandScope("甲事务所", ("甲所",), "https://example.invalid/", site_evidence=(site,)),
    ))
    brand = report["brand_analysis"][firm_key("甲事务所")]
    expected = ("hit", "pending")
    assert brand["mention"]["denominator_members"] == expected
    assert brand["recommendation"]["numerator_members"] == ("hit",)
    assert brand["recommendation"]["unknown_members"] == ("pending",)
    assert brand["recommendation"]["value"] is None
    assert brand["candidate_recommendation_members"] == ("pending",)
    assert brand["by_intent"]["选律师"]["recommendation"]["denominator_members"] == expected
    by_id = {item["observation_id"]: item for item in brand["reasons"]}
    assert by_id["hit"]["reference_pages"][0]["url"] == "https://www.example.invalid/service"
    assert by_id["hit"]["original"]["kind"] == "raw_evidence"
    assert by_id["hit"]["state"] == "unverified"
    assert by_id["pending"]["extraction_state"] == "pending_review"
    assert brand["official_coverage"]["recommendation"]["inline"]["observed_members"] == ("hit",)
    assert brand["official_coverage"]["knowledge"]["panel"]["checked_members"] == ("knowledge", "knowledge-2")
    assert brand["site_evidence"][0]["ref"]["object_id"] == site.object_id
    assert report["stability_summary"]["recommendation"]["measured_pairs"] == 0
    assert report["stability_summary"]["recommendation"]["unknown_pairs"] == 1
    assert report["stability_summary"]["recommendation"]["not_applicable_pairs"] == 1

    observations = ObservationService(store)
    original = observations.read(actor, hit).original
    first_bundle = observations.effective_reference_view(actor, hit).original
    revised = dict(supplement, evidence_revision=2, panel_references=[
        {"ordinal": 1, "url": "https://different.invalid/service"},
    ])
    observations.import_batch(actor, ImportBatch("hit-revised", questions, "exploratory", (
        ImportRecord(observations.evidence.read_raw(actor, original), raw(revised)),
    )))
    next_snapshot = MetricService(store).compute_metrics(actor, MetricQuery(questions, "exploratory", "快速")).ref
    revised_report = comparison_report(store, actor, next_snapshot)
    revised_reason = revised_report["brand_analysis"][firm_key("甲事务所")]["reasons"][0]
    assert revised_reason["reference_pages"][0]["url"] == "https://www.example.invalid/service"
    assert revised_reason["reference_evidence"]["object_id"] == first_bundle.object_id
