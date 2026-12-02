from test_bootstrap import implementation
from test_imports import project
from test_artifacts_reviews import fixture_case


def test_valid_id_does_not_supply_semantic_support(project):
    _, _, assets, _, actor, request, text, _ = fixture_case(project)
    staged = assets.stage_artifact(actor, request, text)
    claims = implementation("knowledge.claims")
    claim = claims.ClaimInput(staged.ref, "fixture-claim", "Different assertion", "Complete content", request.facts[0].evidence,
                              "Official source fact.", "legal")
    checked = claims.ClaimService(assets.store).verify_claim(actor, claim,
        lambda value: claims.SemanticCheck("unrelated", "The source doesn't address this assertion", "fixture"))
    assert checked.structural_ok and checked.semantic_state == "unrelated"
    assert checked.professional_state == "pending" and checked.research_gap
    assert claims.ClaimService(assets.store).claims_for(actor, staged.ref) == (checked,)


def test_unknowns_and_review_layers_remain_separate(project):
    _, _, assets, _, actor, request, text, _ = fixture_case(project)
    staged = assets.stage_artifact(actor, request, text)
    claims = implementation("knowledge.claims")
    claim = claims.ClaimInput(staged.ref, "legal", "Example", "Complete content", request.facts[0].evidence, "bad anchor", "legal")
    checked = claims.ClaimService(assets.store).verify_claim(actor, claim,
        lambda _: (_ for _ in ()).throw(AssertionError("invalid anchors must not be assessed")))
    assert checked.structural_ok is False and checked.semantic_state == "unknown"
    assert checked.owner_state == checked.professional_state == "pending"
