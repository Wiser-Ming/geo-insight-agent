from dataclasses import asdict
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json

import pytest

from geo_insight.agent.public_sources import record_public_snapshot
from geo_insight.analytics.metrics import MetricService
from geo_insight.delivery.channel_registry import ChannelRegistry
from geo_insight.delivery.channels import (
    CHANNEL_CHECKS, ChannelAssessmentInput, ChannelCheck, ChannelFee,
)
from geo_insight.delivery.graph import _publishing_channels
from geo_insight.security.egress import PublicSnapshot
from geo_insight.security.redaction import public_condition
from test_imports import project


def _request(public: str, publisher: str | None, evidence, now, *, conditions=None, fee=None):
    conditions = conditions or (f"publisher_entry={publisher}", "channel=official-website")
    checks = {name: ChannelCheck("confirmed", evidence, now - timedelta(hours=1),
                                 now + timedelta(days=10), conditions)
              for name in CHANNEL_CHECKS}
    return ChannelAssessmentInput("official-website", public, False, checks, fee,
                                  ("核对官方入口", "确认账号"), publisher_entry=publisher,
                                  platform="测试机构官网")


def _analysis(public: str, evidence):
    return {"target": {"name": "测试机构", "website": public},
            "capture_pages": [{"role": "verified_brand_website", "url": public,
                               "evidence": asdict(evidence)}],
            "analysis": {"domains": {}, "observations": []}}


def test_channel_registry_versions_and_loads_into_delivery(project):
    store, actor, _ = project
    now = datetime.now(timezone.utc)
    public = "https://brand.example/article"
    publisher = "https://brand.example/admin/editor"
    site = record_public_snapshot(store, actor, PublicSnapshot(public, public, b"content", "text/html", 200, ()))
    rules = record_public_snapshot(store, actor, PublicSnapshot(
        publisher, publisher, b"official rules", "text/html", 200, ()))
    first = ChannelRegistry(store).record(
        actor, _request(public, publisher, rules, now), target_scope="brand.example", source="controlled")
    assert first.revision == 1
    latest = ChannelRegistry(store).latest(actor, "official-website")
    assert latest and latest[0] == first
    fee = ChannelFee("free", "CNY", 0, 0, "article",
                     ChannelCheck("confirmed", rules, now - timedelta(hours=1), now + timedelta(days=10),
                                  (f"publisher_entry={publisher}", "channel=official-website")))
    second = ChannelRegistry(store).record(
        actor, _request(public, publisher, rules, now, fee=fee), target_scope="brand.example")
    assert second.revision == 2
    old, _ = ChannelRegistry(store).read(actor, first)
    assert old.fees is None
    new, _ = ChannelRegistry(store).read(actor, second)
    assert new.fees and new.fees.kind == "free"
    own = _publishing_channels(store, actor, _analysis(public, site))[0]
    assert own["publisher_entry"] == publisher
    assert own["publisher_entry_state"] == "verified"
    assert own["state"] == "eligible"


def test_unrelated_public_page_cannot_verify_the_publisher(project):
    store, actor, _ = project
    now = datetime.now(timezone.utc)
    public = "https://brand.example/article"
    publisher = "https://brand.example/admin/editor"
    site = record_public_snapshot(store, actor, PublicSnapshot(public, public, b"content", "text/html", 200, ()))
    unrelated = record_public_snapshot(store, actor, PublicSnapshot(
        "https://other.example/note", "https://other.example/note", b"ordinary note", "text/html", 200, ()))
    request = _request(public, publisher, unrelated, now)
    ChannelRegistry(store).record(actor, request, target_scope="brand.example")
    own = _publishing_channels(store, actor, _analysis(public, site))[0]
    assert own["publisher_entry"] is None
    assert own["publisher_entry_state"] == "unknown"
    assert own["state"] == "pending"


def test_channel_publisher_redacts_query_parameters(project):
    store, actor, _ = project
    now = datetime.now(timezone.utc)
    public = "https://brand.example/article"
    publisher = "https://brand.example/admin/editor?token=secret"
    site = record_public_snapshot(store, actor, PublicSnapshot(public, public, b"content", "text/html", 200, ()))
    rules = record_public_snapshot(store, actor, PublicSnapshot(
        publisher, publisher, b"official rules", "text/html", 200, ()))
    condition = "说明 HTTPS://brand.example/private?token=sec'ret;mode=1,2#frag，保留说明"
    fee = ChannelFee("free", "CNY", 0, 0, "article",
                     ChannelCheck("confirmed", rules, now - timedelta(hours=1), now + timedelta(days=10),
                                  (condition,)))
    ChannelRegistry(store).record(actor, _request(public, publisher, rules, now, fee=fee),
                                  target_scope="brand.example")
    own = _publishing_channels(store, actor, _analysis(public, site))[0]
    assert "token" not in (own["publisher_entry"] or "")
    serialized = __import__("json").dumps(own, ensure_ascii=False)
    assert "token" not in serialized and "sec'ret" not in serialized
    assert "mode=1" not in serialized and "frag" not in serialized
    assert "说明" in serialized and "保留说明" in serialized


def test_export_uses_the_sanitized_channel_projection(project, tmp_path):
    from geo_insight.collection.commands import export_run_bundle

    store, actor, _ = project
    now = datetime.now(timezone.utc)
    public = "https://brand.example/article"
    publisher = "https://brand.example/admin/editor?token=secret"
    site = record_public_snapshot(store, actor, PublicSnapshot(public, public, b"content", "text/html", 200, ()))
    rules = record_public_snapshot(store, actor, PublicSnapshot(
        publisher, publisher, b"official rules", "text/html", 200, ()))
    conditions = (f"publisher_entry={publisher}", "channel=official-website",
                  "note=HTTPS://brand.example/private?next=https://inner.example/q?mark=INNERQ'x;b=1#frag，保留说明",
                  "frag=HTTPS://brand.example/page#https://inner.example/f?mark=INNERF")
    ChannelRegistry(store).record(actor, _request(public, publisher, rules, now, conditions=conditions),
                                  target_scope="brand.example")
    own = _publishing_channels(store, actor, _analysis(public, site))[0]
    report = {"analysis": {}, "publishing_channels": [own], "status": {"publishability": "conditional"}}
    detail = {"delivery": {"state": "ready_for_review", "report": report, "artifacts": [], "strategies": []}}
    bundle = export_run_bundle(store, actor, detail, tmp_path / "bundle", "run-1")
    for path in (tmp_path / "bundle").iterdir():
        if path.suffix == ".json":
            serialized = path.read_text(encoding="utf-8")
            for marker in ("token", "sec'ret", "mode=1", "#frag", "INNERQ", "INNERF", "inner.example"):
                assert marker not in serialized, path.name
    assert "说明" in (tmp_path / "bundle" / "channels.json").read_text(encoding="utf-8")
    for name, digest in bundle["files"].items():
        assert sha256((tmp_path / "bundle" / name).read_bytes()).hexdigest() == digest
    json.loads((tmp_path / "bundle" / "sha256-manifest.json").read_text(encoding="utf-8"))


def test_public_condition_does_not_reproject_urls_inside_a_consumed_url():
    queried = public_condition(
        "说明 HTTPS://brand.example/r?next=https://inner.example/q?mark=INNERQ'x;b=1#frag，保留说明")
    assert "https://brand.example/r" in queried
    assert "inner.example" not in queried and "INNERQ" not in queried and "frag" not in queried
    assert "保留说明" in queried
    fragmented = public_condition("HTTPS://brand.example/page#https://inner.example/f?mark=INNERF")
    assert fragmented == "https://brand.example/page"
    independent = public_condition(
        "一 https://one.example/a?x=1 说明，二 https://two.example/b?y=2 说明二")
    assert "https://one.example/a" in independent and "https://two.example/b" in independent
    assert "x=1" not in independent and "y=2" not in independent
    assert "说明" in independent and "说明二" in independent


def test_cross_project_channel_evidence_is_rejected(project):
    store, actor, _ = project
    other = store.init_project("other")
    now = datetime.now(timezone.utc)
    public = "https://brand.example/article"
    publisher = "https://brand.example/admin/editor"
    rules = record_public_snapshot(store, other, PublicSnapshot(
        publisher, publisher, b"official rules", "text/html", 200, ()))
    with pytest.raises(PermissionError):
        ChannelRegistry(store).record(actor, _request(public, publisher, rules, now),
                                      target_scope="brand.example")
