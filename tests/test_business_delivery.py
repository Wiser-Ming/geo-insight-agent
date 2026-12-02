from dataclasses import asdict
import asyncio
import json

import pytest

from geo_insight.agent.public_sources import record_public_snapshot
from geo_insight.analytics.comparison import comparison_report
from geo_insight.analytics.metrics import MetricQuery, MetricService
from geo_insight.casework.questions import Question, QuestionService, SamplingConditions, Q01_PROMPT
from geo_insight.observations.imports import ImportBatch, ImportRecord, ObservationService
from geo_insight.security.egress import PublicSnapshot
from test_imports import make_obs, project, raw


def test_business_findings_distinguish_panel_inline_and_verified_page(project):
    from geo_insight.delivery.business_findings import build_business_findings

    store, actor, _ = project
    fee_question = "首次咨询怎样问费用？"
    questions = QuestionService(store).freeze_questions(
        actor, [Question("Q01", Q01_PROMPT, "recommendation", "选择律师"),
                Question("Q02", fee_question, "knowledge", "了解费用")],
        SamplingConditions("豆包", "快速", "Asia/Shanghai", 2),
    )
    url, second = "https://service.example.org/guide", "https://social.example.org/clip"
    usable = []
    for identity, question, entries in (("first", Q01_PROMPT, [url, url, second]),
                                         ("second", Q01_PROMPT, [url]), ("fee", fee_question, [])):
        item = make_obs(identity, "请核对律师的执业信息及咨询范围。")
        item.update(exact_prompt=question, source_type="consumer_web",
                    visible_citation_state="panel_observed" if entries else "not_checked",
                    visible_citations=[{"ordinal": i, "url": value} for i, value in enumerate(entries, 1)])
        usable.append(ImportRecord(raw(item)))
    ObservationService(store).import_batch(actor, ImportBatch("business-evidence", questions, "formal", tuple(usable)))
    snapshot = MetricService(store).compute_metrics(actor, MetricQuery(questions, "formal", "快速")).ref
    comparison = comparison_report(store, actor, snapshot)
    captures = []
    for page, text in ((url, "请参阅律师执业信息及服务范围"), (second, "资料以执业信息为准"),
                       (second, "旧版资料需要重新核对")):
        ref = record_public_snapshot(store, actor, PublicSnapshot(
            page, page, f"<p>{text}</p><script>hiddenMarker()</script>".encode(), "text/html", 200, (),
        ))
        captures.append({"url": page, "final_url": page, "evidence": asdict(ref),
                         "role": "independent_citation_capture"})

    business = build_business_findings(store, actor, snapshot, comparison, captures)
    first = next(group for group in business["groups"] if group.get("question_id") == "Q01")
    assert len(first["panel"]["denominator_members"]) == 2
    assert len(first["panel"]["sources"][0]["numerator_members"]) == 2
    assert first["inline"]["denominator_members"] == []
    assert len(first["inline"]["unchecked_members"]) == 2
    by_url = {item["public_url"]: item for item in business["sources"]}
    assert by_url[url]["verification_state"] == "archived"
    assert by_url[url]["anchor"] == "请参阅律师执业信息及服务范围"
    assert by_url[second]["verification_state"] == "conflicting_versions"
    assert not by_url[second].get("anchor")
    assert "hiddenMarker" not in str(business)
    assert any(card["question_group"] == "Q02" and card["state"] == "needs_review"
               for card in business["findings"])
    assert build_business_findings(store, actor, snapshot, comparison, [])["sources"][0]["verification_state"] == "reference_seen"


def _action(**changes):
    action = {
        "title": "为首次咨询准备问题清单", "finding_keys": ["Q01-panel"],
        "method_keys": ["query-intent", "same-query-retest"],
        "priority_reason": "有明确的咨询题意，适合先做小范围试验", "owner_role": "内容编辑",
        "steps": ["准备确认服务范围所需的问题", "提交编辑和律师审核"],
        "deliverable": "一份完整的咨询清单", "prerequisites": ["确认目标和审核负责人"],
        "acceptance": "上线前核对文案与来源",
        "retest": {"question_ids": ["Q01"], "baseline_definition": "同一题原有面板记录",
                   "outcome_metrics": ["可见来源覆盖"], "comparison_conditions": "平台与轮次保持一致"},
    }
    return action | changes


class BusinessModel:
    model_id = "controlled-model"

    def __init__(self, *actions):
        self.actions = actions
        self.requests = []

    def structured(self, action, prompt, schema, **kwargs):
        self.requests.append((action, prompt))
        return schema.model_validate({"actions": list(self.actions)})


def test_business_actions_use_verified_facts_and_label_unsupported_hypotheses():
    from geo_insight.delivery.live_content import generate_business_actions

    model = BusinessModel(_action(), _action(channel_key="unregistered"),
                          _action(method_keys=["invented-method"]), _action(finding_keys=["other-run"]),
                          _action(acceptance="保证提升 45%"), _action(steps=["发到 https://madeup.example", "提交复核"]),
                          _action(retest={**_action()["retest"], "question_ids": ["Q02"]}))
    packet = {"scope_key": "one-snapshot", "goal": "首次咨询", "groups": [{"question_id": "Q01"}, {"question_id": "Q02"}],
              "findings": [{"key": "Q01-panel", "state": "observed", "question_group": "Q01",
                            "statement": "面板中可见来源", "evidence": ["observation"]}], "channels": []}
    result = generate_business_actions(model, packet)
    assert len(result["actions"]) == 1
    assert result["actions"][0]["state"] == "hypothesis"
    assert result["rejected"] == 6


def test_no_source_uses_model_for_actionable_draft_without_publishability():
    from geo_insight.delivery.editorial import compose_business_copy
    from geo_insight.delivery.live_content import generate_business_actions

    model = BusinessModel(_action())
    packet = {"scope_key": "no-citation", "goal": "如何选择服务机构", "groups": [{"question_id": "Q01"}],
              "findings": [{"key": "Q01-panel", "state": "needs_review", "question_group": "Q01",
                            "statement": "未核定来源"}], "sources": [], "channels": []}
    result = generate_business_actions(model, packet)
    assert model.requests
    assert "same-query-retest" in model.requests[0][1]
    assert result["actions"][0]["state"] == "hypothesis"
    assert result["actions"][0]["channel_key"] is None
    assert result["actions"][0]["retest"]["question_ids"] == ["Q01"]
    drafts = compose_business_copy("成都离婚律师推荐", True)
    assert {item["kind"] for item in drafts} == {"article", "video", "website_outline"}
    assert all(item["state"] == "pending_review" and len(item["body"]) > 100 for item in drafts)


def test_invalid_research_plan_can_publish_supported_partial_answer(tmp_path):
    from geo_insight.delivery.report_revisions import DeliveryRevisionService
    from test_collection_snapshot_version import ControlledFixtureCollector, _first_pass, _run_fixture

    store, actor, service, run, collector = _run_fixture(tmp_path, ControlledFixtureCollector(), repetitions=1)
    asyncio.run(_first_pass(tmp_path, store, actor, service, run, collector))
    detail = service.status(actor, run)
    research = detail["research"] | {"stop_reason": "invalid_plan"}
    with store.transaction() as con:
        con.execute("UPDATE collection_research SET result=? WHERE project_id=? AND run_id=?",
                    (json.dumps(research), actor.project_id, run.object_id))
    revisions = DeliveryRevisionService(store)
    result = revisions.refresh(actor, run, allow_model=False)
    answer = result["report"]["business_delivery"]
    assert answer["status"] == "partial" and answer["scope"]["included"] == 1
    assert answer["generation"]["state"] == "rules_only"
    assert {item["kind"] for item in answer["drafts"]} == {"article", "video", "website_outline"}
    assert "研究计划校验未通过" in " ".join(answer["open_items"])
    assert collector.sends == 1


def test_repeat_business_refresh_keeps_refs_and_does_not_repeat_model_call(tmp_path):
    from geo_insight.delivery.report_revisions import DeliveryRevisionService
    from test_collection_snapshot_version import ControlledFixtureCollector, _first_pass, _run_fixture

    store, actor, service, run, collector = _run_fixture(tmp_path, ControlledFixtureCollector(), repetitions=1)
    asyncio.run(_first_pass(tmp_path, store, actor, service, run, collector))
    revisions = DeliveryRevisionService(store)
    before = revisions.refresh(actor, run, allow_model=False)
    again = revisions.refresh(actor, run, allow_model=False)
    assert before["report"]["business_delivery"]["findings"]
    assert before == again and collector.sends == 1
    with store.connection() as con:
        assert con.execute("SELECT COUNT(*) FROM run_attempts WHERE kind='model'").fetchone()[0] == 0


@pytest.mark.parametrize('generation_state', ['model_supported', 'knowledge_grounded'])
def test_model_config_loss_preserves_prior_answer_and_artifact_revisions(tmp_path, monkeypatch, generation_state):
    from geo_insight.agent.live import LiveModel
    from geo_insight.delivery.report_revisions import DeliveryRevisionConflict, DeliveryRevisionService
    from test_collection_snapshot_version import ControlledFixtureCollector, _first_pass, _run_fixture

    store, actor, service, run, collector = _run_fixture(tmp_path, ControlledFixtureCollector(), repetitions=1)
    asyncio.run(_first_pass(tmp_path, store, actor, service, run, collector))
    detail = service.status(actor, run)
    previous = detail["delivery"]
    previous["report"]["business_delivery"]["generation"]["state"] = generation_state
    with store.transaction() as con:
        con.execute("UPDATE collection_research SET result=?, delivery=? WHERE project_id=? AND run_id=?",
                    (json.dumps(detail["research"] | {"mode": "deepseek_live"}), json.dumps(previous),
                     actor.project_id, run.object_id))
        artifact_count = con.execute("SELECT COUNT(*) FROM artifact_revisions").fetchone()[0]
    monkeypatch.setattr(LiveModel, "configured", lambda: None)
    revisions = DeliveryRevisionService(store)
    with pytest.raises(DeliveryRevisionConflict, match="已保留上一份答复"):
        revisions.refresh(actor, run)
    assert service.status(actor, run)["delivery"] == previous
    with store.connection() as con:
        assert con.execute("SELECT COUNT(*) FROM artifact_revisions").fetchone()[0] == artifact_count


def test_model_backed_business_refresh_reuses_the_actual_run_ledger(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from geo_insight.agent.live import LiveModel, LiveSession
    from geo_insight.agent.models import ModelReply, ModelService, ProviderGrant
    from geo_insight.delivery.report_revisions import DeliveryRevisionService
    from test_collection_snapshot_version import ControlledFixtureCollector, _first_pass, _run_fixture

    store, actor, service, run, collector = _run_fixture(tmp_path, ControlledFixtureCollector(), repetitions=1)
    asyncio.run(_first_pass(tmp_path, store, actor, service, run, collector))
    detail = service.status(actor, run)
    with store.transaction() as con:
        con.execute("INSERT INTO live_agent_runs VALUES (?, ?, ?, ?, ?, NULL)",
                    (actor.project_id, run.object_id, "controlled", "deepseek-flash", "Question?"))
        con.execute("UPDATE collection_research SET result=? WHERE project_id=? AND run_id=?",
                    (json.dumps(detail["research"] | {"mode": "deepseek_live"}), actor.project_id, run.object_id))

    class Provider:
        is_external = False

        def __init__(self):
            self.calls = []

        def invoke(self, request, *, timeout):
            schema = request.response_schema.__name__
            self.calls.append(schema)
            if schema == "Draft":
                result = {"title": "首次咨询准备清单", "summary": "先明确咨询目标，再逐项记录材料和后续安排。",
                          "prose": "咨询前写下希望解决的问题、已经确认的信息和仍待核对的事项。"
                                   "询问咨询需要的材料和提供方式，约定谁负责处理。"
                                   "逐项记录各自负责的任务，把获得的答复和需要补证的内容分别填写。"
                                   "结束时明确下一次联系的时间和方式，避免遗漏还需确认的条件。",
                          "evidence_ids": sorted(request.allowed_evidence_ids), "factual_sentences": []}
            else:
                result = {"BusinessPlan": {"actions": [_action()]},
                          "DraftReview": {"state": "requires_professional_review", "issues": []},
                          "ClaimReview": {"state": "supported", "reason": "采样题目可核对"}}[schema]
            return ModelReply("deepseek-flash", result, (), 100, 60)

    provider = Provider()
    gateway = ModelService(service.runs, provider, ProviderGrant(True, False, "deepseek-flash", 2_000_000,
                                                                 8_000_000, live_run=run))
    session = LiveSession(actor, run, "deepseek-flash", gateway, "Question?", {})
    monkeypatch.setattr(LiveModel, "configured", lambda: SimpleNamespace(session=lambda *_: session))
    revisions = DeliveryRevisionService(store)
    before = revisions.refresh(actor, run)
    calls = list(provider.calls)
    after = revisions.refresh(actor, run)
    assert before == after and calls == provider.calls and collector.sends == 1
    assert calls == ["BusinessPlan", "Draft", "DraftReview", "ClaimReview"]
    business = after["report"]["business_delivery"]
    assert business["generation"]["state"] == "model_supported"
    assert any(item["origin"] == "reviewable_artifact" and item["title"] == "首次咨询准备清单"
               for item in business["drafts"])
    assert service.runs.usage_summary(actor, run)["estimated_spent_micros"] == 0


@pytest.mark.parametrize(("heading", "faq"), [("   ", [["问题", "回答"], ["问题二", "回答二"]]),
                                               ("家事服务", [["问题", " "], ["问题二", "回答二"]])])
def test_model_website_validates_layout_before_any_artifact_can_be_staged(heading, faq):
    from geo_insight.delivery.live_content import generate_draft

    class Model:
        model_id = "controlled-model"
        seed = "家事服务"

        def structured(self, action, prompt, schema, **kwargs):
            assert schema.__name__ == "Draft"
            return schema.model_validate({"title": "家事服务介绍", "summary": "咨询前需要准备的问题",
                                          "prose": "先整理咨询问题并核对预约方式。" * 10, "h1": heading,
                                          "faq": faq, "evidence_ids": sorted(kwargs['evidence_ids']), "factual_sentences": []})

    from geo_insight.core.access import Ref
    from geo_insight.delivery.artifacts import FactBinding
    with pytest.raises(ValueError, match="H1 或 FAQ"):
        generate_draft(Model(), "website", "target-page",
                       (FactBinding("F1", "页面可核对", Ref("case", "raw_evidence", "source", 1), "页面可核对"),))
