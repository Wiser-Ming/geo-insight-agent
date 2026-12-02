from dataclasses import replace

import pytest

from geo_insight.agent.public_sources import record_public_snapshot
from geo_insight.core.access import Ref, Role
from geo_insight.security.egress import PublicSnapshot
from test_bootstrap import implementation
from test_imports import project


def fixture_case(project):
    store, actor, questions = project
    d = implementation("casework.diagnosis")
    m = implementation("analytics.metrics")
    artifact = implementation("delivery.artifacts")
    reviews = implementation("delivery.reviews")
    url = "https://public.example/family"
    original = record_public_snapshot(store, actor, PublicSnapshot(
        url, url, b"<title>Current title</title><h1>Current heading</h1><p>Official source fact.</p>",
        "text/html", 200, ()))
    metrics = m.MetricService(store).compute_metrics(actor, m.MetricQuery(questions, "exploratory", "快速"))
    diag = d.DiagnosisService(store).build_diagnosis(actor, d.DiagnosisInput(metrics.ref,
        (d.Claim("claim", "An observed case gap", "gap", (original,)),), "industry"), [])
    facts = (artifact.FactBinding("fact", "Official source states a fact", original, "Official source fact."),)
    request = artifact.ArtifactRequest("example", "content", diag, facts)
    text = artifact.DraftText(title="Topic", summary="Summary", body="## Explanation\n\nComplete content about the facts.")
    return artifact, reviews, artifact.ArtifactService(store), reviews.ReviewService(store), actor, request, text, url


def test_complete_draft_and_site_diff_need_real_diagnosis(project):
    a, _, service, _, actor, request, body, url = fixture_case(project)
    with pytest.raises(LookupError):
        service.stage_artifact(actor, replace(request, diagnosis=Ref(actor.project_id, "diagnosis", "missing", 1)), body)
    with pytest.raises(ValueError, match="body"):
        service.stage_artifact(actor, request, replace(body, body=""))
    with pytest.raises(ValueError, match="anchor"):
        service.stage_artifact(actor, replace(request, facts=(replace(request.facts[0], anchor="invented"),)), body)
    site = replace(request, key="web", kind="website", page_url=url, page_before=request.facts[0].evidence)
    draft = service.stage_artifact(actor, site, replace(body, h1="New heading", faq=(("Question", "Answer"),),
                                                        internal_links=(url,), structured_data={"@type": "WebPage"}))
    assert draft.before["title"] == ("Current title",) and draft.before["h1"] == ("Current heading",)
    assert draft.text.h1 == "New heading"


def test_approval_requires_applicable_semantic_and_role_checks(project):
    _, r, service, reviews, actor, request, body, _ = fixture_case(project)
    draft = service.stage_artifact(actor, request, body)
    demo = replace(actor, actor_id="demonstrator", role=Role.REVIEWER)
    legal = replace(actor, actor_id="legal", role=Role.LEGAL_REVIEWER)
    incorrect = r.FactReview("fact", request.facts[0].evidence, "conflicting", "Read the source")
    command = r.ReviewCommand(draft.ref, draft.review_id, "one", "approve", (incorrect,), "review note")
    with pytest.raises(PermissionError):
        reviews.submit_review(demo, command)
    with pytest.raises(ValueError, match="semantic"):
        reviews.submit_review(legal, command)
    supported = (replace(incorrect, state="supported"),)
    with pytest.raises(ValueError, match="whole draft"):
        reviews.submit_review(legal, replace(command, findings=supported))
    accepted = replace(command, findings=supported, all_material_claims_reviewed=True, reviewed_body_sha256=draft.review_sha256)
    decision = reviews.submit_review(legal, accepted)
    assert decision.state == "approved" and reviews.submit_review(legal, accepted) == decision
    with pytest.raises(ValueError, match="idempotency"):
        reviews.submit_review(legal, replace(accepted, reason="edited note"))
    service.stage_artifact(actor, request, replace(body, summary="Revised summary"))
    with pytest.raises(ValueError, match="current"):
        reviews.submit_review(legal, replace(accepted, idempotency_key="new"))


def test_changed_evidence_needs_a_new_whole_draft_review_and_keeps_the_old_version(project):
    _, r, service, reviews, actor, request, body, _ = fixture_case(project)
    store = service.store
    draft = service.stage_artifact(actor, request, body)
    legal = replace(actor, actor_id="legal", role=Role.LEGAL_REVIEWER)
    original = request.facts[0].evidence
    first = reviews.submit_review(legal, r.ReviewCommand(
        draft.ref, draft.review_id, "evidence-v1", "approve",
        (r.FactReview("fact", original, "supported", "Read the original source"),), "professional review",
        all_material_claims_reviewed=True, reviewed_body_sha256=draft.review_sha256,
    ))
    assert first.state == "approved" and service.state(actor, draft.ref) == "approved"

    other = record_public_snapshot(store, actor, PublicSnapshot(
        "https://public.example/revised", "https://public.example/revised",
        b"<title>Revised title</title><h1>Revised heading</h1><p>Official source fact.</p>",
        "text/html", 200, ()))
    revised = service.stage_artifact(actor, replace(request, facts=(replace(request.facts[0], evidence=other),)), body)
    assert revised.ref.revision == draft.ref.revision + 1
    with pytest.raises(ValueError, match="current"):
        reviews.submit_review(legal, r.ReviewCommand(
            draft.ref, draft.review_id, "evidence-v1-replay", "approve",
            (r.FactReview("fact", original, "supported", "Read the original source"),), "professional review",
            all_material_claims_reviewed=True, reviewed_body_sha256=draft.review_sha256,
        ))
    with pytest.raises(ValueError, match="whole draft"):
        reviews.submit_review(legal, r.ReviewCommand(
            revised.ref, revised.review_id, "evidence-v2", "approve",
            (r.FactReview("fact", other, "supported", "Read the revised source"),), "professional review",
        ))
    second = reviews.submit_review(legal, r.ReviewCommand(
        revised.ref, revised.review_id, "evidence-v2", "approve",
        (r.FactReview("fact", other, "supported", "Read the revised source"),), "professional review",
        all_material_claims_reviewed=True, reviewed_body_sha256=revised.review_sha256,
    ))
    assert second.state == "approved"
    assert service.state(actor, draft.ref) == "approved" and service.state(actor, revised.ref) == "approved"


def test_invalidation_after_approval(project):
    _, r, service, reviews, actor, request, body, _ = fixture_case(project)
    draft = service.stage_artifact(actor, request, body)
    other = service.stage_artifact(actor, replace(request, key="other"), body)
    legal = replace(actor, actor_id="legal", role=Role.LEGAL_REVIEWER)
    evidence = request.facts[0].evidence
    decision = reviews.submit_review(legal, r.ReviewCommand(draft.ref, draft.review_id, "verify", "approve",
        (r.FactReview("fact", evidence, "supported", "Read the source"),), "professional review",
        all_material_claims_reviewed=True, reviewed_body_sha256=draft.review_sha256))
    assert set(reviews.invalidate_dependents(actor, evidence)) == {draft.ref, other.ref}
    assert service.state(actor, draft.ref) == "stale"
    assert service.state(actor, other.ref) == "stale"
    assert decision.state == "approved"


def test_generated_content_revisions_share_frozen_run_budget(project):
    store, actor, questions = project
    _, _, service, _, _, request, _, _ = fixture_case(project)
    b = implementation("agent.budgets")
    p = implementation("agent.models")
    r = implementation("agent.run_store")
    runs = r.RunService(store)
    run = runs.create_run(actor, questions, replace(b.BudgetPolicy(), content_revisions=1))
    runs.admit_tasks(actor, run, ("draft",))
    content = {"title": "Verified fixture", "summary": "Example", "body": "Full draft",
               "evidence_ids": [request.facts[0].evidence.object_id]}
    replies = [p.ModelReply("fixture", {**content, "body": body}, (), 5, 4) for body in ("Full draft", "Revision")]
    service_model = p.ModelService(runs, p.ScriptedProvider(replies), p.ProviderGrant())
    for revision in (1, 2):
        draft = service.generate_artifact(actor, request, service_model, run=run, task_id="draft", model_id="fixture")
        assert draft.ref.revision == revision
    with pytest.raises(b.BudgetExceeded, match="content revisions"):
        service.generate_artifact(actor, request, service_model, run=run, task_id="draft", model_id="fixture")
