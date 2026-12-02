from dataclasses import replace
from datetime import datetime, timedelta, timezone

from geo_insight.agent.public_sources import record_public_snapshot
from geo_insight.core.access import Ref
from geo_insight.delivery.channel_authority import AuthorityDecision, AuthoritySource, ChannelAuthority
from geo_insight.delivery.channels import ChannelAssessmentInput, ChannelCheck, ChannelFee
from geo_insight.security.egress import PublicSnapshot
from test_imports import project


def _fixture(project):
    store, actor, _ = project
    at = datetime.now(timezone.utc)
    url = "https://journal.example.org/rules"
    excerpt = "不收审稿费，录用后每篇收3000元版面费"
    evidence = record_public_snapshot(store, actor, PublicSnapshot(
        url, url, f"<p>{excerpt}</p>".encode(), "text/html", 200, ()))
    check = ChannelCheck("confirmed", evidence, at - timedelta(minutes=5), None)
    source = AuthoritySource(
        "legal-journal", "期刊社", url, ("fees",), sha256=evidence.object_id,
        decisions={"fees": AuthorityDecision("confirmed", excerpt, {
            "kind": "range", "currency": "CNY", "minimum_minor": 300000,
            "maximum_minor": 300000, "unit": "article", "scope": "publication"})},
    )
    authority = ChannelAuthority(actor.project_id, (source,))
    target = Ref(actor.project_id, "brand_candidate", "target", 1)
    target_data = {"website": "https://brand.example/", "supporting_urls": []}
    return store, actor, at, evidence, check, authority, target, target_data, excerpt


def test_fee_evidence_must_cover_the_claimed_scope(project):
    store, actor, at, evidence, check, authority, target, target_data, excerpt = _fixture(project)
    free = ChannelFee("free", "CNY", 0, 0, "article", check)
    request = ChannelAssessmentInput("legal-journal", "https://brand.example/article", False,
                                     {"fees": check}, free)
    result, _, _ = authority.attest(store, actor, request, target, target_data,
                                    {"checks": {"fees": excerpt}}, at)
    assert result.fees.verification.state == "unknown"


def test_fee_evidence_confirms_the_exact_publication_range(project):
    store, actor, at, evidence, check, authority, target, target_data, excerpt = _fixture(project)
    fee = ChannelFee("range", "CNY", 300000, 300000, "article", check)
    request = ChannelAssessmentInput("legal-journal", "https://brand.example/article", False,
                                     {"fees": check}, fee)
    result, _, _ = authority.attest(store, actor, request, target, target_data,
                                    {"checks": {"fees": excerpt}}, at)
    assert result.fees.verification.state == "confirmed"
    assert result.fees.scope == "publication"


def test_old_free_rule_cannot_confirm_a_mixed_fee_excerpt(project):
    store, actor, at, evidence, check, authority, target, target_data, excerpt = _fixture(project)
    source = replace(authority.sources[0], decisions={"fees": AuthorityDecision("confirmed", excerpt)})
    old = ChannelAuthority(actor.project_id, (source,))
    free = ChannelFee("free", "CNY", 0, 0, "article", check)
    request = ChannelAssessmentInput("legal-journal", "https://brand.example/article", False,
                                     {"fees": check}, free)
    result, _, _ = old.attest(store, actor, request, target, target_data,
                              {"checks": {"fees": excerpt}}, at)
    assert result.fees.verification.state == "unknown"
