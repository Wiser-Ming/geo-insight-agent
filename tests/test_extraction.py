import pytest

from geo_insight.core.access import Actor, Role
from test_bootstrap import implementation
from test_imports import make_obs, project, raw


def seed(project, answer):
    imports = implementation("observations.imports")
    extraction = implementation("analytics.extraction")
    store, actor, questions = project
    batch = imports.ImportBatch("seed", questions, "exploratory",
                               (imports.ImportRecord(raw(make_obs(answer=answer))),))
    observation = imports.ObservationService(store).import_batch(actor, batch).observations[0]
    return extraction, extraction.ExtractionService(store), actor, observation


def test_ordinal_and_negation_are_not_positive_rank(project):
    answer = "不是官方排名。\n1. 成都甲律所\n不推荐成都乙律所。"
    ex, service, actor, ref = seed(project, answer)
    staged = service.stage_extraction(actor, ref, ex.ExtractionCandidate((
        ex.MentionCandidate("成都甲律所", "firm", "1. 成都甲律所", "mention", rank=1),
        ex.MentionCandidate("成都乙律所", "firm", "不推荐成都乙律所。", "recommended"),
    )))
    current = service.read(actor, staged)
    assert current.entity_matches[0].rank is None
    assert current.entity_matches[1].stance == "negated"
    assert current.state == "pending_review"


def test_span_and_same_name_need_review(project):
    ex, service, actor, ref = seed(project, "可以先问张三律师。另有人同名张三律师。")
    with pytest.raises(ValueError, match="original"):
        service.stage_extraction(actor, ref, ex.ExtractionCandidate((
            ex.MentionCandidate("张三律师", "lawyer", "原文未出现的定位", "mention"),
        )))
    staged = service.stage_extraction(actor, ref, ex.ExtractionCandidate((
        ex.MentionCandidate("张三律师", "lawyer", "可以先问张三律师。", "recommended", affiliation="未经核实律所"),
    )))
    match = service.read(actor, staged).entity_matches[0]
    assert match.entity_key is None
    assert match.affiliation_verified is False
    reviewer = Actor(actor.project_id, "test-reviewer", Role.REVIEWER)
    with pytest.raises(ValueError, match="Unresolved"):
        service.review_extraction(reviewer, staged, ex.ExtractionReview("approve", "先试审批"))


def test_extraction_review_preserves_previous_revision(project):
    ex, service, actor, ref = seed(project, "推荐成都甲律所。")
    candidate = ex.ExtractionCandidate((ex.MentionCandidate("成都甲律所", "firm", "推荐成都甲律所。", "recommended"),))
    staged = service.stage_extraction(actor, ref, candidate)
    assert service.stage_extraction(actor, ref, candidate) == staged
    review = ex.ExtractionReview("approve", "人工确认")
    with pytest.raises(PermissionError):
        service.review_extraction(actor, staged, review)
    reviewer = Actor(actor.project_id, "reviewer", Role.REVIEWER)
    reviewed = service.review_extraction(reviewer, staged, review)
    assert reviewed.revision == staged.revision + 1
    assert service.read(actor, staged).state == "pending_review"
    assert service.read(actor, reviewed).state == "approved"
    assert service.read(actor, reviewed).observation == ref
    assert service.stage_extraction(actor, ref, candidate) == reviewed
    with pytest.raises(ValueError, match="stale"):
        service.review_extraction(reviewer, staged, review)
