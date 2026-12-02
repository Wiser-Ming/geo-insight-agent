from dataclasses import asdict
import json

import pytest

from geo_insight.agent.public_sources import record_public_snapshot
from geo_insight.analytics.metrics import MetricQuery, MetricService
from geo_insight.casework.acceptance import BrandCandidate, CaseService
from geo_insight.casework.questions import Question, QuestionService, SamplingConditions
from geo_insight.core.access import Ref
from geo_insight.evidence.lineage import LineageService
from geo_insight.knowledge.claims import ClaimService
from geo_insight.observations.imports import ImportBatch, ImportRecord, ObservationService
from geo_insight.security.egress import PublicSnapshot
from geo_insight.web.rendering import PREVIEW_CSP
from test_imports import make_obs, project, raw


def test_sampling_detail_reports_planned_imported_failed_and_missing(project):
    from geo_insight.delivery.graph import _sampling_detail

    store, actor, questions = project
    plan = {"slots": [{"slot_id": f"s{i}", "position": i, "question_id": "Q01"} for i in range(1, 11)]}
    with store.transaction() as con:
        con.execute("INSERT INTO runs(project_id, run_id, snapshot, policy, policy_digest, overrun) "
                    "VALUES (?, ?, ?, ?, ?, 0)",
                    (actor.project_id, "run-1", json.dumps(asdict(questions)), "{}", "0" * 64))
        con.execute("INSERT INTO collection_runs(project_id, run_id, plan, mode, state) VALUES (?, ?, ?, ?, ?)",
                    (actor.project_id, "run-1", json.dumps(plan), "browser_live", "complete"))
        for i in range(1, 11):
            state = "imported" if i <= 9 else "failed"
            observation = f"obs-{i}" if i <= 9 else None
            con.execute("INSERT INTO collection_slots(project_id, run_id, slot_id, position, state, intent_at, "
                        "observation_id) VALUES (?, ?, ?, ?, ?, ?, ?)",
                        (actor.project_id, "run-1", f"s{i}", i, state, None, observation))
    detail = _sampling_detail(store, Ref(actor.project_id, "run", "run-1", 1))
    assert detail["planned"] == 10 and detail["imported"] == 9 and detail["failed"] == 1
    assert detail["state"] == "partial" and detail["missing_slots"] == ["s10"]
    with store.transaction() as con:
        con.execute("UPDATE collection_slots SET state='imported', observation_id='obs-10' "
                    "WHERE project_id=? AND run_id=? AND slot_id='s10'", (actor.project_id, "run-1"))
    complete = _sampling_detail(store, Ref(actor.project_id, "run", "run-1", 1))
    assert complete["imported"] == 10 and complete["state"] == "complete"
    with store.transaction() as con:
        con.execute("UPDATE collection_slots SET state='failed', observation_id=NULL WHERE project_id=? AND run_id=?",
                    (actor.project_id, "run-1"))
    empty = _sampling_detail(store, Ref(actor.project_id, "run", "run-1", 1))
    assert empty["imported"] == 0 and empty["failed"] == 10 and empty["state"] == "empty"
    with store.transaction() as con:
        con.execute("UPDATE collection_slots SET state='captured', observation_id='captured-1' "
                    "WHERE project_id=? AND run_id=? AND slot_id='s1'", (actor.project_id, "run-1"))
    captured = _sampling_detail(store, Ref(actor.project_id, "run", "run-1", 1))
    assert captured["imported"] == 0 and captured["state"] == "waiting"
    assert captured["waiting_slots"] == ["s1"] and "s1" in captured["missing_slots"]
    with store.transaction() as con:
        con.execute("UPDATE collection_slots SET state='awaiting_operator', observation_id=NULL "
                    "WHERE project_id=? AND run_id=? AND slot_id='s1'", (actor.project_id, "run-1"))
    waiting = _sampling_detail(store, Ref(actor.project_id, "run", "run-1", 1))
    assert waiting["state"] == "waiting" and waiting["waiting_slots"] == ["s1"]
    from geo_insight.collection.scheduler import CollectionService
    service = CollectionService(store).sampling_status(actor, Ref(actor.project_id, "run", "run-1", 1))
    assert service["state"] == "waiting" and service["waiting_slots"] == ["s1"]
    assert CollectionService(store).status(
        actor, Ref(actor.project_id, "run", "run-1", 1))["sampling"]["state"] == "waiting"


def test_claim_status_separates_anchor_and_fact_support():
    from geo_insight.delivery.graph import _claim_status

    drafts = {"artifacts": [{
        "ref": {"project_id": "case", "kind": "artifact", "object_id": "a", "revision": 1},
        "kind": "content",
        "evidence": [{"fact_id": "F1", "statement": "页面存在"}],
        "claims": [
            {"claim_id": "F1", "structural_ok": True, "semantic_state": "supported",
             "assessor": "reviewer", "reason": "matched", "evidence": {}, "research_gap": None},
            {"claim_id": "F2", "structural_ok": True, "semantic_state": "partial",
             "assessor": "reviewer", "reason": "half", "evidence": {}, "research_gap": "source_quality"},
            {"claim_id": "F3", "structural_ok": True, "semantic_state": "conflicting",
             "assessor": "reviewer", "reason": "conflict", "evidence": {}, "research_gap": "source_quality"},
            {"claim_id": "F4", "structural_ok": True, "semantic_state": "supported",
             "assessor": "deterministic_literal_verifier", "reason": "literal", "evidence": {},
             "research_gap": None},
        ],
    }]}
    rows = {row["claim_id"]: row for row in _claim_status(drafts)}
    assert rows["F1"]["fact_state"] == "supported"
    assert rows["F2"]["fact_state"] == "partial"
    assert rows["F3"]["fact_state"] == "conflicting"
    assert rows["F4"]["anchor_state"] == "verified" and rows["F4"]["fact_state"] == "unknown"


def test_claim_status_uses_public_review_reason_and_keeps_review_ref():
    from geo_insight.delivery.graph import _claim_status

    drafts = {"artifacts": [{
        "ref": {"project_id": "case", "kind": "artifact", "object_id": "a", "revision": 1},
        "kind": "content", "state": "approved",
        "evidence": [{"fact_id": "F1", "statement": "页面存在"}],
        "claims": [{"claim_id": "F1", "structural_ok": True, "semantic_state": "supported",
                    "assessor": "deterministic_literal_verifier", "evidence": {}, "research_gap": None}],
    }]}
    findings = {("a", 1, "F1"): {"state": "supported", "reason": "secret?token=PRIVATE",
                                 "review_ref": {"project_id": "case", "kind": "artifact_review",
                                                "object_id": "r", "revision": 1}}}
    row = _claim_status(drafts, findings)[0]
    assert row["fact_state"] == "supported"
    assert row["reason"] == "专业审核逐条结论"
    assert row["review_ref"]["object_id"] == "r"
    assert "PRIVATE" not in json.dumps(row, ensure_ascii=False)


def test_old_review_does_not_support_a_new_artifact_revision():
    from geo_insight.delivery.graph import _claim_status

    drafts = {"artifacts": [{
        "ref": {"project_id": "case", "kind": "artifact", "object_id": "a", "revision": 2},
        "kind": "content", "state": "pending_review",
        "evidence": [{"fact_id": "F1", "statement": "页面存在"}],
        "claims": [{"claim_id": "F1", "structural_ok": True, "semantic_state": "supported",
                    "assessor": "deterministic_literal_verifier", "evidence": {}, "research_gap": None}],
    }]}
    old = {("a", 1, "F1"): {"state": "supported", "reason": "old",
                            "review_ref": {"project_id": "case", "kind": "artifact_review",
                                           "object_id": "old", "revision": 1}}}
    row = _claim_status(drafts, old)[0]
    assert row["anchor_state"] == "verified"
    assert row["fact_state"] == "unknown"
    assert row["review_ref"] is None


def test_publishability_requires_current_professional_review_and_fact_support():
    from geo_insight.delivery.graph import _delivery_status
    state = {"sampling_state": "complete", "provenance": "browser_live"}
    claim = {"semantic_state": "supported", "assessor": "deterministic_literal_verifier"}
    pending = {"artifacts": [
        {"kind": "content", "state": "pending_review", "claims": [claim]},
        {"kind": "website", "state": "pending_review", "claims": [claim]},
    ]}
    eligible = [{"state": "eligible"}]
    status = _delivery_status(state, pending, eligible)
    assert status["verification"]["literal_anchor"] == "verified"
    assert status["professional_review"] == "pending_review"
    assert status["verification"]["fact_support"] == "supported"
    assert status["verification"]["fact_counts"] == {"supported": 2}
    assert status["publishability"] == "conditional"
    assert status["release_state"] == "pending_professional_review"

    approved = {"artifacts": [
        {"kind": "content", "state": "approved", "claims": [claim]},
        {"kind": "website", "state": "approved", "claims": [claim]},
    ]}
    status = _delivery_status(state, approved, eligible)
    assert status["publishability"] == "publishable"
    assert status["release_state"] == "ready_for_publication"

    partial = {"artifacts": [
        {"kind": "content", "state": "approved", "claims": [claim]},
    ]}
    status = _delivery_status(state, partial, eligible)
    assert status["drafts"] == "partial"
    assert status["professional_review"] == "approved"
    assert status["publishability"] == "conditional"
    assert status["release_state"] == "draft_incomplete"

    extra = {"artifacts": [
        {"kind": "content", "state": "approved", "claims": [claim, {"semantic_state": "unknown"}]},
        {"kind": "website", "state": "approved", "claims": [claim]},
    ]}
    status = _delivery_status(state, extra, eligible)
    assert status["verification"]["literal_anchor"] == "partial"
    assert status["publishability"] == "conditional"

    stale = {"artifacts": [
        {"kind": "content", "state": "pending_review", "claims": [claim]},
        {"kind": "website", "state": "approved", "claims": [claim]},
    ]}
    assert _delivery_status(state, stale, eligible)["publishability"] == "conditional"
    assert _delivery_status(state, approved, [{"state": "blocked"}])["publishability"] == "not_publishable"


def test_delivery_channel_separates_public_content_and_verified_publisher_entry(project):
    from datetime import datetime, timedelta, timezone
    from geo_insight.agent.public_sources import record_public_snapshot
    from geo_insight.analytics.metrics import MetricService
    from geo_insight.delivery.graph import _publishing_channels
    from geo_insight.security.egress import PublicSnapshot

    store, actor, questions = project
    now = datetime.now(timezone.utc)
    public = "https://brand.example/article"
    publisher = "https://brand.example/admin/editor"
    site = record_public_snapshot(store, actor, PublicSnapshot(
        public, public, b"<h1>Public content</h1>", "text/html", 200, ()))
    rules = record_public_snapshot(store, actor, PublicSnapshot(
        publisher, publisher, b"<h1>Official rules and submission</h1>", "text/html", 200, ()))
    conditions = (f"publisher_entry={publisher}", "channel=official-website")
    checks = {name: {"state": "confirmed", "evidence": asdict(rules),
                     "checked_at": (now - timedelta(hours=1)).isoformat(),
                     "expires_at": (now + timedelta(days=30)).isoformat(),
                     "conditions": list(conditions)}
              for name in ("official_rules", "eligibility", "publish_path",
                           "account_access", "owner_authorization", "content_review")}
    fee = {"kind": "free", "currency": "CNY", "minimum_minor": 0, "maximum_minor": 0,
           "unit": "article", "verification": {"state": "confirmed", "evidence": asdict(rules),
                                               "checked_at": (now - timedelta(hours=1)).isoformat(),
                                               "expires_at": (now + timedelta(days=30)).isoformat(),
                                               "conditions": list(conditions)}}
    analysis = {"target": {"name": "测试机构", "website": public},
                "capture_pages": [{"role": "verified_brand_website", "url": public,
                                   "evidence": asdict(site)}],
                "channel_evidence": {"publisher_entry": publisher, "checks": checks, "fees": fee},
                "analysis": {"domains": {}, "observations": []}}
    own = _publishing_channels(store, actor, analysis)[0]
    assert own["public_entry"] == public
    assert own["publisher_entry"] == publisher
    assert own["publisher_entry_state"] == "verified"
    assert own["state"] == "eligible"
    assert own["platform_state"] == "allowed"
    assert own["project_state"] == "authorized"
    assert own["checks"]["publish_path"]["evidence"] == asdict(rules)

    from geo_insight.delivery.graph import run_historical_delivery

    store, actor, _ = project
    brand = "测试家事机构"
    url = "https://case.example/service?token=private-signature#private-fragment"
    prompt = "成都离婚律师推荐，保密来访人代号 SECRET-PROMPT-MATERIAL"
    questions = QuestionService(store).freeze_questions(
        actor, [Question("Q01", prompt, "recommendation", "综合选择")],
        SamplingConditions("豆包", "快速", "Asia/Shanghai", 2), seed=prompt,
    )
    original = record_public_snapshot(store, actor, PublicSnapshot(
        url, url,
        ('<title>测试家事机构的服务栏目</title><meta name="description" content="当前简介">'
         '<h1>家事协商资料</h1><p>服务栏目为初访者提供资料目录和咨询说明。</p>'
         '<a href="/contact">咨询入口</a><a href="/team?token=private-link">团队</a>'
         '<script>malicious()</script>').encode(),
        "text/html", 200, (),
    ))
    observation = make_obs("reviewed-sample", answer="样本回答把测试家事机构列为候选。")
    observation["exact_prompt"] = prompt
    observation["source_type"] = "consumer_web"
    observation["visible_citation_state"] = "panel_observed"
    observation["visible_citations"] = [{"ordinal": 1, "url": url},
                                        {"ordinal": 2, "url": "https://legal.example/guide"}]
    observation_ref = ObservationService(store).import_batch(
        actor, ImportBatch("archive", questions, "formal", (ImportRecord(raw(observation)),)),
    ).observations[0]
    snapshot = MetricService(store).compute_metrics(actor, MetricQuery(questions, "formal", "快速")).ref
    candidate = CaseService(store).record_candidate(
        actor, BrandCandidate(brand, (observation_ref.object_id,), url, "verified", (url,), (original,), snapshot),
    )

    first = run_historical_delivery(store, actor, snapshot)
    second = run_historical_delivery(store, actor, snapshot)
    assert first == second
    assert first["report"]["provenance"] == "historical_replay"
    status = first["report"]["status"]
    assert status["sampling"] == "historical" and status["drafts"] == "complete"
    assert status["sampling_detail"] == {}
    assert status["professional_review"] == "pending_review"
    assert status["channel_access"] == "pending" and status["publishability"] == "conditional"
    assert first["report"]["claim_status"]
    assert first["report"]["claim_status"][0]["anchor_state"] == "verified"
    assert first["report"]["claim_status"][0]["fact_state"] == "unknown"
    metric_claim = first["report"]["metric_claims"][0]
    assert metric_claim["fact_state"] == "unknown"
    assert metric_claim["value"] is None
    assert observation_ref.object_id in metric_claim["denominator_members"]
    assert observation_ref.object_id in metric_claim["unknown_members"]
    assert first["report"]["target"]["ref"] == asdict(candidate)
    assert first["report"]["analysis"]["sample_groups"]["recommendation"]["members"] == [observation_ref.object_id]
    assert first["publishing_channels"][0]["state"] == "pending"
    assert first["publishing_channels"][0]["fee_state"] == "unknown"
    assert first["publishing_channels"][0]["channel_role"] == "own_channel"
    own = first["publishing_channels"][0]
    assert own["public_entry"].startswith("https://")
    assert own["publisher_entry"] is None
    assert own["publisher_entry_state"] == "unknown"
    assert own["platform_state"] == "unknown" and own["project_state"] == "unknown"
    assert set(own["checks"]) >= {"official_rules", "eligibility", "publish_path", "account_access",
                                  "owner_authorization", "content_review", "fees"}
    assert own["owner_role"] and own["prerequisites"] and "missing:publish_path" in own["blockers"]
    observed = [entry for entry in first["publishing_channels"] if entry["channel_role"] == "observed_source"]
    assert observed, first["report"]["analysis"]["domains"]
    assert observed[0]["state"] == "reference_only"
    assert observed[0]["publish_candidate"] is False and observed[0]["publisher_entry"] is None
    assert observed[0]["platform_state"] == "unknown"
    assert observed[0]["project_state"] == "not_applicable"
    assert observed[0]["owner_role"] and observed[0]["prerequisites"] and observed[0]["blockers"]
    assert observed[0]["coverage"]["panel_numerator"] == 1
    assert {item["kind"] for item in first["artifacts"]} == {"content", "website"}
    article = next(item for item in first["artifacts"] if item["kind"] == "content")
    body = article["proposed"]["body"]
    assert len(body) >= 800
    for heading in ("## 本次研究的用户问题", "## 官网已归档信息", "## 常见问题", "## 发布前必须核对", "## 参考来源"):
        assert heading in body
    assert "测试家事机构" in article["proposed"]["title"]
    assert all(verdict.semantic_state == "supported" for verdict in
               ClaimService(store).claims_for(actor, Ref(**article["ref"])))
    site = next(item for item in first["artifacts"] if item["kind"] == "website")
    assert site["before"]["meta_description"] == ["当前简介"]
    assert all(site["proposed"][key] for key in ("title", "meta", "h1", "body", "faq", "internal_links"))
    assert site["prototype"]["csp"] == PREVIEW_CSP
    assert "当前页面" in site["prototype"]["html"] and "malicious()" not in site["prototype"]["html"]
    for item in first["artifacts"]:
        ref = Ref(**item["ref"])
        claims = ClaimService(store).claims_for(actor, ref)
        assert claims and all(verdict.structural_ok for verdict in claims)
        assert all(verdict.professional_state == "pending" for verdict in claims)
        lineage = LineageService(store).trace(actor, ref, "sources")
        assert snapshot in lineage.refs and original in lineage.refs and observation_ref in lineage.refs
    serialized = json.dumps(first, ensure_ascii=False)
    assert all(secret not in serialized for secret in ("private_conversation_url", "private-signature",
                                                       "private-fragment", "private-link", "SECRET-PROMPT-MATERIAL"))
    with pytest.raises(PermissionError):
        run_historical_delivery(store, actor, Ref("other-project", snapshot.kind, snapshot.object_id, 1))


def test_equivalent_brand_scopes_can_be_reused_by_consecutive_runs(project):
    from geo_insight.delivery.collection_report import _find_target

    store, actor, questions = project
    brand = "测试家事机构"
    url = "https://case.example/service"
    evidence = record_public_snapshot(store, actor, PublicSnapshot(
        url, url, b"<h1>Confirmed site material</h1>", "text/html", 200, (),
    ))
    sample = make_obs("eligible-brand", answer=brand)
    sample["source_type"] = "consumer_web"
    observation = ObservationService(store).import_batch(
        actor, ImportBatch("merged", questions, "formal", (ImportRecord(raw(sample)),)),
    ).observations[0]
    metrics = MetricService(store)
    snapshots = [metrics.compute_metrics(actor, MetricQuery(questions, "formal", "快速",
                                         window_start=f"2026-11-28T{hour}:00:00+08:00")).ref
                 for hour in (18, 19, 20)]
    for snapshot in snapshots[:2]:
        CaseService(store).record_candidate(
            actor, BrandCandidate(brand, (observation.object_id,), url, "verified", (url,), (evidence,), snapshot),
        )
    analysis = {"observations": [{"observation_id": observation.object_id, "group": "recommendation",
                                 "entities": [{"name": brand, "anchor_matches_original": True}]}]}
    candidate = _find_target(store, actor, snapshots[2], analysis,
                             {"scope": {"collection_run_id": "current-run"}, "pages": {url: {}}})
    assert candidate["name"] == brand
    assert candidate["metric_scope"] == asdict(snapshots[2])


def _evidence(kind="raw_evidence", object_id="a" * 64):
    return {"project_id": "case", "kind": kind, "object_id": object_id, "revision": 1}


def test_content_article_is_complete_and_domain_agnostic():
    from geo_insight.delivery.editorial import ObservedQuestion, compose_content_article

    evidence = _evidence()
    questions = [ObservedQuestion("Q01", "obs-1", "recommendation", "评估标准", evidence)]
    text, facts = compose_content_article(
        brand="杭州清源净化", url="https://clean.example/air?from=feed", questions=questions,
        mentions=[{"name": "杭州清源净化", "evidence": evidence}],
        site_fields={"title": ["办公室空气净化方案"], "h1": ["办公室空气净化方案"],
                     "body": ["服务范围包括选型、安装与维护"], "internal_links": ["https://clean.example/faq"]},
        site_anchors=["办公室空气净化方案", "服务范围包括选型、安装与维护"], site_evidence=evidence,
        intents=["评估标准"], known_limits=["本次仅覆盖一条观测"],
    )
    body = text.body
    assert len(body) >= 800
    for heading in ("## 本次研究的用户问题", "## 回答中可见的品牌片段", "## 官网已归档信息",
                    "## 常见问题", "## 发布前必须核对", "## 参考来源"):
        assert heading in body
    assert "杭州清源净化" in text.title and "杭州清源净化" in body
    assert not {"离婚", "律所", "成都"} & set(body)
    assert len(facts) == 4
    assert all(fact.anchor in fact.statement and fact.anchor in body for fact in facts)
    assert "from=feed" not in body and "from=feed" not in facts[0].statement


def test_observed_channels_are_reference_only_and_keep_coverage():
    from geo_insight.delivery.editorial import observed_channels

    analysis = {
        "pages": {"p1": {"url": "https://www.zhihu.com/question/1?utm=x"}},
        "observations": [{"panel": [{"url": "https://www.zhihu.com/question/1"}], "inline": [],
                          "reference_evidence": _evidence("reference_bundle", "b" * 64)}],
        "domains": {"zhihu.com": {"panel": {"numerator_members": ["o1", "o2"],
                                           "denominator_members": ["o1", "o2", "o3", "o4", "o5", "o6"]},
                                  "inline": {"numerator_members": [],
                                             "denominator_members": ["o1", "o2", "o3", "o4", "o5", "o6"]}}},
    }
    entries = observed_channels(target={"website": "https://brand.example/"}, analysis=analysis)
    assert len(entries) == 1
    entry = entries[0]
    assert entry["channel_role"] == "observed_source" and entry["publish_candidate"] is False
    assert entry["state"] == "reference_only" and entry["public_entry"] == "https://www.zhihu.com/question/1"
    assert entry["coverage"] == {"panel_numerator": 2, "panel_denominator": 6,
                                 "inline_numerator": 0, "inline_denominator": 6}
    assert entry["fee_state"] == "unknown" and entry["account_requirement"] == "账号类型与访问权限未核验"
    assert entry["evidence"] == [_evidence("reference_bundle", "b" * 64)]


def test_source_page_prefers_service_page_over_news_page():
    from geo_insight.delivery.graph import _source_page

    pages = [
        {"role": "verified_brand_website", "url": "https://site.example/news/1",
         "anchor": "合成资讯 | 律所动态", "focus_score": 9, "fields": {}, "evidence": _evidence()},
        {"role": "verified_brand_website", "url": "https://site.example/cn/Service_Details/1323",
         "anchor": "婚姻家事法律 – 青禾测试律师事务所", "focus_score": 1, "fields": {}, "evidence": _evidence()},
        {"role": "verified_brand_website", "url": "https://site.example/",
         "anchor": "首页 – 青禾测试律师事务所", "focus_score": 1, "fields": {}, "evidence": _evidence()},
    ]
    assert _source_page(pages, "https://site.example/")["url"].endswith("Service_Details/1323")
    assert _source_page(pages[:1], "https://site.example/")["url"].endswith("/news/1")


def test_page_chrome_is_not_quoted_in_drafts():
    from geo_insight.delivery.editorial import quotable_anchors

    assert quotable_anchors(["Chrome", "Firefox", "你的浏览器版本过低，可能导致网站不能正常访问！",
                             "打开微信，扫一扫二维码订阅我们的微信公众号"]) == []
    assert quotable_anchors(["婚姻家事法律 – 青禾测试律师事务所"]) == ["婚姻家事法律 – 青禾测试律师事务所"]
