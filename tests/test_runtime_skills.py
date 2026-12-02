import pytest

from geo_insight.core.access import Ref
from test_artifacts_reviews import fixture_case
from test_bootstrap import implementation
from test_imports import project


def test_two_skills_load_only_for_matching_live_tasks(project):
    _, _, assets, _, actor, request, text, _ = fixture_case(project)
    staged = assets.stage_artifact(actor, request, text)
    skills = implementation("agent.skills")
    claim_module = implementation("knowledge.claims")
    channels = implementation("delivery.channels")
    registry = skills.SkillRegistry(assets.store)
    assert registry.select_skill("brand_identity", ()) is None
    legal = registry.select_skill("legal_authority", ("verify_claim",))
    assert legal.name == "legal-claim-review" and legal.version
    value = claim_module.ClaimInput(staged.ref, "example", "Example", "Complete content", request.facts[0].evidence,
                                   "Official source fact.", "legal")
    result = registry.run_skill(actor, legal, value, allowed_tools=("verify_claim",))
    assert result.kind == "program_check" and result.result.structural_ok
    channel = registry.select_skill("channel_access", ("assess_channel",))
    outcome = registry.run_skill(actor, channel, channels.ChannelAssessmentInput("court", None, True, {}, None),
                                 allowed_tools=("assess_channel",))
    assert outcome.result.state == "reference_only"


def test_skill_cannot_expand_tool_allowlist_or_forge_skill_version(project):
    store, actor, _ = project
    skills = implementation("agent.skills")
    registry = skills.SkillRegistry(store)
    legal = registry.select_skill("legal_authority", ("verify_claim",))
    with pytest.raises(PermissionError):
        registry.run_skill(actor, legal, None, allowed_tools=())
    with pytest.raises(PermissionError):
        registry.run_skill(actor, skills.SkillRef(legal.name, "modified", legal.digest), None, allowed_tools=("verify_claim",))
def test_skill_digest_is_stable_across_windows_checkout_line_endings(project, tmp_path):
    store, _, _ = project
    registry = implementation("agent.skills").SkillRegistry(store)
    expected = registry.select_skill("legal_authority", ("verify_claim",))
    original = registry.root / "legal-claim-review" / "SKILL.md"
    copy = tmp_path / "legal-claim-review" / "SKILL.md"
    copy.parent.mkdir()
    copy.write_bytes(original.read_text(encoding="utf-8").replace("\n", "\r\n").encode())
    registry.root = tmp_path
    assert registry.select_skill("legal_authority", ("verify_claim",)) == expected
