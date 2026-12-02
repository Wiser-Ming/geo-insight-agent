from datetime import datetime, timedelta, timezone

import pytest

from geo_insight.agent.public_sources import record_public_snapshot
from geo_insight.security.egress import PublicSnapshot
from test_bootstrap import implementation
from test_imports import project


def test_citation_popularity_does_not_grant_channel_access(project):
    c = implementation("delivery.channels")
    store, actor, _ = project
    at = datetime.now(timezone.utc)
    channel = c.ChannelAssessmentInput("research.example", "https://research.example/write", False, {}, None)
    source = c.SourceAssessmentInput(c.CitationCoverage(("one", "two"), ("one", "two"), ("one",)),
                                     "unknown", (), channel)
    result = c.ChannelService(store).evaluate_source(actor, source, at)
    assert result.citations.panel == (2, 2)
    assert result.feasibility.state == "pending"
    assert "official_rules" in result.feasibility.missing_checks
    assert c.ChannelService(store).assess_channel(actor, c.ChannelAssessmentInput(
        "court.example", None, True, {}, None), at).state == "reference_only"


def test_fee_and_account_evidence_expire_independently(project):
    c = implementation("delivery.channels")
    store, actor, _ = project
    at = datetime.now(timezone.utc)
    uri = "https://public.example/write"
    evidence = record_public_snapshot(store, actor, PublicSnapshot(uri, uri, b"platform rules", "text/html", 200, ()))
    confirmed = c.ChannelCheck("confirmed", evidence, at - timedelta(hours=1), at + timedelta(days=1),
                               (f"publisher_entry={uri}", "channel=public.example"))
    expired = c.ChannelCheck("confirmed", evidence, at - timedelta(days=1), at - timedelta(hours=1))
    checks = {key: confirmed for key in ("official_rules", "eligibility", "publish_path", "owner_authorization", "content_review")}
    checks["account_access"] = expired
    fees = c.ChannelFee("range", "CNY", 30000, 50000, "service", confirmed)
    channel = c.ChannelAssessmentInput("public.example", uri, False, checks, fees, publisher_entry=uri)
    decision = c.ChannelService(store).assess_channel(actor, channel, at)
    assert decision.state == "pending"
    assert decision.missing_checks == ("account_access",)
    assert decision.fees == fees
    checks["account_access"] = confirmed
    assert c.ChannelService(store).assess_channel(actor, channel, at).state == "eligible"
    unknown = c.ChannelFee("unknown", None, None, None, None, expired)
    decision = c.ChannelService(store).assess_channel(actor, c.ChannelAssessmentInput(
        channel.channel_id, uri, False, checks, unknown, publisher_entry=uri), at)
    assert decision.state == "pending" and decision.missing_checks == ("fees",)
    assert decision.fees is None


def test_public_content_page_cannot_confirm_the_publisher_path(project):
    c = implementation("delivery.channels")
    store, actor, _ = project
    at = datetime.now(timezone.utc)
    public = "https://site.example/article"
    evidence = record_public_snapshot(store, actor, PublicSnapshot(
        public, public, b"<h1>Public article</h1>", "text/html", 200, ()))
    confirmed = c.ChannelCheck("confirmed", evidence, at - timedelta(hours=1), at + timedelta(days=1))
    checks = {key: confirmed for key in ("official_rules", "eligibility", "publish_path",
                                         "account_access", "owner_authorization", "content_review")}
    decision = c.ChannelService(store).assess_channel(actor, c.ChannelAssessmentInput(
        "site.example", public, False, checks, None), at)
    assert decision.state == "pending"
    assert "publish_path" in decision.missing_checks
    assert decision.details["publish_path"]["state"] == "unknown"
    assert decision.platform_state == "unknown"


def test_verified_publisher_entry_is_separate_and_traceable(project):
    c = implementation("delivery.channels")
    store, actor, _ = project
    at = datetime.now(timezone.utc)
    public = "https://site.example/article"
    publisher = "https://site.example/admin/editor"
    evidence = record_public_snapshot(store, actor, PublicSnapshot(
        publisher, publisher, b"<h1>Editorial rules and submission</h1>", "text/html", 200, ()))
    conditions = (f"publisher_entry={publisher}", "channel=site.example")
    confirmed = c.ChannelCheck("confirmed", evidence, at - timedelta(hours=1), at + timedelta(days=1), conditions)
    checks = {key: confirmed for key in ("official_rules", "eligibility", "publish_path",
                                         "account_access", "owner_authorization", "content_review")}
    fees = c.ChannelFee("free", "CNY", 0, 0, "article", confirmed)
    decision = c.ChannelService(store).assess_channel(actor, c.ChannelAssessmentInput(
        "site.example", public, False, checks, fees, publisher_entry=publisher), at)
    assert decision.state == "eligible"
    assert decision.platform_state == "allowed"
    assert decision.project_state == "authorized"
    assert decision.details["publish_path"]["evidence"]["object_id"] == evidence.object_id
    assert f"publisher_entry={publisher}" in decision.details["publish_path"]["conditions"]
    assert decision.details["fees"]["kind"] == "free"


def test_cross_project_channel_evidence_is_rejected(project):
    c = implementation("delivery.channels")
    store, actor, _ = project
    other = store.init_project("other")
    at = datetime.now(timezone.utc)
    evidence = record_public_snapshot(store, other, PublicSnapshot(
        "https://other.example/rules", "https://other.example/rules", b"rules", "text/html", 200, ()))
    check = c.ChannelCheck("confirmed", evidence, at - timedelta(hours=1), at + timedelta(days=1))
    with pytest.raises(PermissionError):
        c.ChannelService(store).assess_channel(actor, c.ChannelAssessmentInput(
            "other.example", None, False, {"official_rules": check}, None), at)
