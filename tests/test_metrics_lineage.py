from dataclasses import replace

import pytest

from geo_insight.analytics.entities import firm_key
from geo_insight.analytics.extraction import ExtractionCandidate, ExtractionReview, ExtractionService, MentionCandidate
from geo_insight.casework.questions import Q01_PROMPT, Question, QuestionService, SamplingConditions
from geo_insight.core.access import Actor, Ref, Role
from geo_insight.observations.imports import ImportBatch, ImportRecord, ObservationService
from test_bootstrap import implementation
from test_imports import make_obs, project, raw


def add(project, key, answer="", *, source="consumer_web", status="complete", supplement=None, prompt=Q01_PROMPT):
    store, actor, questions = project
    entry = make_obs(key, answer, status)
    entry["source_type"] = source
    entry["exact_prompt"] = prompt
    payload = None if supplement is None else raw(supplement)
    return ObservationService(store).import_batch(
        actor, ImportBatch(key, questions, "exploratory", (ImportRecord(raw(entry), payload),))
    ).observations[0]


def approve(project, ref, picks):
    store, actor, _ = project
    service = ExtractionService(store)
    draft = service.stage_extraction(actor, ref, ExtractionCandidate(tuple(picks)))
    reviewer = Actor(actor.project_id, "fixture-reviewer", Role.REVIEWER)
    return service.review_extraction(reviewer, draft, ExtractionReview("approve", "fixture review"))


def test_denominator_unknowns_top_and_intent_coverage(project):
    metrics = implementation("analytics.metrics")
    store, actor, _ = project
    qset = QuestionService(store).freeze_questions(actor, [
        Question("Q01", Q01_PROMPT, "recommendation", "选律师"),
        Question("Q02", "离婚程序是什么？", "knowledge", "程序知识"),
    ], SamplingConditions("豆包", "快速", "Asia/Shanghai", 2))
    project = store, actor, qset
    named_answer = "甲律所排名第1。也可以咨询甲律所。"
    hit = add(project, "hit", named_answer)
    approve(project, hit, [
        MentionCandidate("甲律所", "firm", "甲律所排名第1。", "recommended", 1, "甲律所排名第1"),
        MentionCandidate("甲律所", "firm", "也可以咨询甲律所。", "mention"),
    ])
    miss = add(project, "miss", "没有具体推荐。")
    approve(project, miss, [])
    add(project, "failed", status="failed")
    add(project, "aux", named_answer, source="api_auxiliary")
    add(project, "fixture", named_answer, source="fixture")
    add(project, "knowledge", "介绍流程。", prompt="离婚程序是什么？")
    query = metrics.MetricQuery(qset, "exploratory", "快速")
    service = metrics.MetricService(store)
    first = service.compute_metrics(actor, query)
    firm = first.entities[firm_key("甲律所")]
    assert first.denominator_members == ("hit", "miss")
    assert first.knowledge_members == ("knowledge",)
    assert first.knowledge_intent_members == {"程序知识": ("knowledge",)}
    assert first.knowledge_intent_coverage.value == 1.0
    assert (firm.mention.numerator_members, firm.mention.value) == (("hit",), 0.5)
    assert firm.top1.value == firm.top3.value == first.ranked.value == 0.5
    assert firm.intent_coverage.value == 1.0
    assert service.compute_metrics(actor, query).ref == first.ref
    add(project, "pending", named_answer)
    blocked = service.compute_metrics(actor, query)
    stat = blocked.entities[firm_key("甲律所")].mention
    assert stat.value is None and stat.preview_value == 0.5
    assert blocked.unknown_members == ("pending",)
    assert blocked.denominator_members == ("hit", "miss", "pending")
    assert service.compute_metrics(actor, replace(query, mode="专家")).ranked.state == "no_data"


def test_reference_panel_and_inline_members_differ(project):
    metrics = implementation("analytics.metrics")
    store, actor, qset = project
    supplement = {"observation_id": "ref", "evidence_revision": 1,
        "visible_citation_state": "panel_and_inline_observed",
        "panel_references": [{"ordinal": 1, "url": "https://example.invalid/a#one"},
                             {"ordinal": 2, "url": "https://example.invalid/a#two"},
                             {"ordinal": 3, "url": "https://example.invalid/b"}],
        "inline_markers": [{"panel_ordinal": 1}]}
    add(project, "ref", "参考资料。", supplement=supplement)
    add(project, "absent", "未见引用。")
    result = metrics.MetricService(store).compute_metrics(actor, metrics.MetricQuery(qset, "exploratory", "快速"))
    assert result.pages["https://example.invalid/a"].panel.numerator_members == ("ref",)
    assert result.pages["https://example.invalid/b"].inline.numerator_members == ()
    assert result.domains["example.invalid"].panel.denominator_members == ("absent", "ref")
    assert result.domains["example.invalid"].inline.value == 0.5


def test_bidirectional_lineage_rejects_cross_project_edges(project):
    metrics = implementation("analytics.metrics")
    lineage = implementation("evidence.lineage")
    store, actor, qset = project
    ref = add(project, "source", "真实原件。")
    snapshot = metrics.MetricService(store).compute_metrics(actor, metrics.MetricQuery(qset, "exploratory", "快速"))
    original = ObservationService(store).read(actor, ref).original
    service = lineage.LineageService(store)
    assert original in service.trace(actor, snapshot.ref, "sources").refs
    assert snapshot.ref in service.trace(actor, original, "dependents").refs
    with pytest.raises(ValueError, match="cycle"):
        service.link(actor, original, snapshot.ref, "supported_by")
    with pytest.raises(LookupError):
        service.link(actor, snapshot.ref, replace(original, revision=99), "supported_by")
    with pytest.raises(PermissionError):
        service.link(actor, snapshot.ref, replace(original, project_id="different"), "supported_by")


def test_duplicate_or_unidentified_session_cannot_inflate_n(project):
    metrics = implementation("analytics.metrics")
    store, actor, qset = project
    imports = ObservationService(store)
    records = []
    for key, session in [("first", "https://example.invalid/case"), ("duplicate", "https://example.invalid/case#copy"), ("missing", None)]:
        data = make_obs(key, "实际文本。")
        data["source_type"] = "consumer_web"
        data["private_conversation_url"] = session
        records.append(ImportRecord(raw(data)))
    imports.import_batch(actor, ImportBatch("identities", qset, "exploratory", tuple(records)))
    value = metrics.MetricService(store).compute_metrics(actor, metrics.MetricQuery(qset, "exploratory", "快速"))
    assert len(value.denominator_members) == 1
    assert len(value.duplicate_capture_members) == 1
    assert value.unverified_capture_members == ("missing",)


def test_inline_only_does_not_mark_panel_checked_and_unknowns_remain(project):
    from geo_insight.observations.imports import ReferenceView
    metrics = implementation("analytics.metrics")
    views = {
        "a": ReferenceView(1, "inline_observed", (), (), None),
        "b": ReferenceView(0, "not_checked", (), (), None),
        "c": ReferenceView(1, "panel_only_observed", ({"url": "https://example.invalid/x"},), (), None),
    }
    pages, _, panel_checked, inline_checked = metrics._reference_rates(views)
    assert panel_checked == ("c",)
    assert inline_checked == ("a", "c")
    assert pages["https://example.invalid/x"].panel.unknown_members == ("a", "b")
    assert pages["https://example.invalid/x"].inline.unknown_members == ("b",)


def test_explicit_inline_reference_counts_only_direct_target_when_both_are_present():
    from geo_insight.observations.imports import ReferenceView
    metrics = implementation("analytics.metrics")
    views = {"sample": ReferenceView(
        1, "panel_and_inline_observed",
        ({"ordinal": 1, "url": "https://example.org/panel"},),
        ({"panel_ordinal": 1, "url": "https://example.net/direct"},),
        None, "observed", "observed",
    )}
    pages, domains, _, _ = metrics._reference_rates(views, direct_inline_urls=True)
    assert pages["https://example.org/panel"].inline.numerator_members == ()
    assert domains["example.net"].inline.numerator_members == ("sample",)


def test_observation_and_extraction_trace_before_metrics(project):
    lineage = implementation("evidence.lineage")
    store, actor, qset = project
    observation = add(project, "short", "推荐甲律所。")
    revision = approve(project, observation, [MentionCandidate("甲律所", "firm", "推荐甲律所。", "recommended")])
    original = ObservationService(store).read(actor, observation).original
    sources = lineage.LineageService(store).trace(actor, revision, "sources").refs
    assert {qset, original, observation} <= set(sources)


def test_visible_inline_anchor_without_target_keeps_inline_category_unknown():
    from geo_insight.observations.imports import ReferenceView
    metrics = implementation("analytics.metrics")
    views = {
        "unresolved": ReferenceView(
            1, "panel_and_inline_observed",
            ({"ordinal": 1, "url": "https://example.org/x"},),
            ({"text": "[1]", "start": 0, "end": 3},),
            None, "observed", "observed",
        ),
        "absent": ReferenceView(1, "not_displayed", (), (), None, "not_displayed", "not_displayed"),
    }
    pages, _, panel_checked, inline_checked = metrics._reference_rates(views, direct_inline_urls=True)
    assert panel_checked == ("absent", "unresolved")
    assert inline_checked == ("absent",)
    inline = pages["https://example.org/x"].inline
    assert inline.unknown_members == ("unresolved",)
    assert inline.value is None
    assert inline.state == "pending_review"
    assert inline.numerator_members == ()
    assert pages["https://example.org/x"].panel.value == 0.5


def test_partial_inline_targets_keep_the_whole_sample_unknown():
    from geo_insight.observations.imports import ReferenceView
    metrics = implementation("analytics.metrics")
    views = {
        "partial": ReferenceView(
            1, "panel_and_inline_observed",
            ({"ordinal": 1, "url": "https://p.example/a"},),
            ({"panel_ordinal": 1}, {"text": "[2]", "start": 4, "end": 7}),
            None, "observed", "observed",
        ),
        "resolved": ReferenceView(
            1, "inline_observed", (),
            ({"url": "https://d.example/b"},), None, "unknown", "observed",
        ),
    }
    pages, domains, _, inline_checked = metrics._reference_rates(views, direct_inline_urls=True)
    assert inline_checked == ("resolved",)
    inline = pages["https://p.example/a"].inline
    assert "partial" in inline.unknown_members
    assert "partial" not in inline.numerator_members
    assert domains["d.example"].inline.numerator_members == ("resolved",)
    assert domains["d.example"].inline.value is None
    assert domains["d.example"].inline.preview_value == 1.0
    assert "partial" in domains["d.example"].inline.unknown_members


def test_fully_resolved_inline_targets_are_checked_and_calculated():
    from geo_insight.observations.imports import ReferenceView
    metrics = implementation("analytics.metrics")
    views = {
        "resolved": ReferenceView(
            1, "inline_observed", (),
            ({"url": "https://d.example/b"},), None, "unknown", "observed",
        ),
    }
    _, domains, _, inline_checked = metrics._reference_rates(views, direct_inline_urls=True)
    assert inline_checked == ("resolved",)
    assert domains["d.example"].inline.value == 1.0


def test_confirmed_inline_absence_is_checked_zero_not_unknown():
    from geo_insight.observations.imports import ReferenceView
    metrics = implementation("analytics.metrics")
    views = {
        "absent": ReferenceView(
            1, "panel_only_observed",
            ({"ordinal": 1, "url": "https://example.org/x"},),
            (), None, "observed", "not_displayed",
        ),
    }
    pages, _, panel_checked, inline_checked = metrics._reference_rates(views, direct_inline_urls=True)
    assert panel_checked == ("absent",)
    assert inline_checked == ("absent",)
    inline = pages["https://example.org/x"].inline
    assert inline.value == 0.0
    assert inline.unknown_members == ()


def test_unresolved_inline_target_stays_unknown_in_a_versioned_snapshot(project):
    metrics = implementation("analytics.metrics")
    store, actor, qset = project
    answer = "参考[1]。"
    supplement = {
        "observation_id": "ref", "evidence_revision": 1,
        "visible_citation_state": "panel_and_inline_observed",
        "panel_state": "observed", "inline_state": "observed",
        "panel_references": [{"ordinal": 1, "url": "https://example.org/x", "title": "参考"}],
        "inline_markers": [{"text": "[1]", "start": 2, "end": 5}],
    }
    ref = add(project, "ref", answer, supplement=supplement)
    absent = {
        "observation_id": "absent", "evidence_revision": 1,
        "visible_citation_state": "not_displayed",
        "panel_state": "not_displayed", "inline_state": "not_displayed",
    }
    add(project, "absent", "未见引用。", supplement=absent)
    result = metrics.MetricService(store).compute_metrics(
        actor, metrics.MetricQuery(qset, "exploratory", "快速"))
    assert result.method_version == "consumer-observation-v6"
    assert result.inline_checked_members == ("absent",)
    page = result.pages["https://example.org/x"]
    assert page.inline.unknown_members == ("ref",)
    assert page.inline.value is None
    assert page.inline.preview_value == 0.0
    assert page.panel.numerator_members == (ref.object_id,)
