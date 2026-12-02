from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from geo_insight.collection.planning import SamplingProfile, expand_questions, freeze_plan
from geo_insight.core.store import open_store
from geo_insight.web.app import WebSettings, create_app


def test_legal_seed_expands_region_and_object_across_five_questions():
    questions = expand_questions("成都离婚律师推荐", 5)
    assert questions[0].prompt == "成都离婚律师推荐"
    assert questions[0].kind == "recommendation"
    assert len(questions) == 5
    assert len({question.prompt for question in questions}) == 5
    assert all("成都" in question.prompt and "离婚律师" in question.prompt for question in questions[1:])
    assert {question.kind for question in questions[1:]} == {"recommendation", "knowledge"}
    assert all(question.intent for question in questions)


def test_air_seed_keeps_the_office_and_product_context():
    questions = expand_questions("杭州办公室空气净化器怎么选", 5)
    assert questions[0].prompt == "杭州办公室空气净化器怎么选"
    assert questions[0].kind == "knowledge"
    assert all("杭州" in question.prompt and "办公室空气净化器" in question.prompt for question in questions[1:])
    assert any("CADR" in question.prompt for question in questions[1:])
    assert any("滤网" in question.prompt for question in questions[1:])


def test_cross_region_seed_keeps_both_regions_without_guessing():
    questions = expand_questions("成都和重庆离婚律师推荐", 5)
    assert "成都" in questions[0].prompt and "重庆" in questions[0].prompt
    assert all("成都、重庆" in question.prompt for question in questions[1:])


def test_ambiguous_seed_uses_a_generic_open_fallback_without_region():
    questions = expand_questions("推荐一下", 5)
    assert all("成都" not in question.prompt and "北京" not in question.prompt for question in questions)
    assert questions[0].prompt == "推荐一下"
    assert len({question.prompt for question in questions}) == 5


def test_explicit_brand_stays_out_of_other_candidates():
    questions = expand_questions("成都离婚律师推荐 四川青禾测试", 5)
    assert all("四川青禾测试" in question.prompt for question in questions)
    assert all("盈科" not in question.prompt for question in questions)


@pytest.mark.parametrize("count", [1, 10])
def test_question_count_boundaries(count):
    questions = expand_questions("成都离婚律师推荐", count)
    assert len(questions) == count
    assert len({question.prompt for question in questions}) == count
    with pytest.raises(ValueError):
        expand_questions("成都离婚律师推荐", count + 11)


def test_frozen_plan_contains_expanded_prompts_and_replays(tmp_path):
    store = open_store(tmp_path / "business.sqlite3")
    actor = store.init_project("case")
    now = datetime.now(timezone.utc)
    questions = expand_questions("杭州办公室空气净化器怎么选", 5)
    plan = freeze_plan(store, actor, "杭州办公室空气净化器怎么选", questions,
                       SamplingProfile(question_count=5, repetitions=2), now, now + timedelta(minutes=30))
    assert len(plan.slots) == 10
    assert {slot.prompt for slot in plan.slots} == {question.prompt for question in questions}
    replay = freeze_plan(store, actor, "杭州办公室空气净化器怎么选", questions,
                         SamplingProfile(question_count=5, repetitions=2), now, now + timedelta(minutes=30))
    assert replay.digest == plan.digest
    assert replay.question_set == plan.question_set


def test_labor_seed_uses_labor_questions_not_family_template():
    questions = expand_questions("深圳劳动仲裁律师推荐", 5)
    assert all("深圳" in question.prompt and "劳动仲裁" in question.prompt for question in questions)
    assert any("仲裁" in question.prompt and "时效" in question.prompt for question in questions[1:])
    assert not any(term in question.prompt for question in questions[1:]
                   for term in ("财产分割", "子女抚养", "家暴"))


def test_non_family_legal_seed_uses_its_own_service_variants():
    criminal = expand_questions("北京刑事辩护律师推荐", 5)
    assert any("侦查" in question.prompt and "审查起诉" in question.prompt for question in criminal[1:])
    assert not any("财产分割" in question.prompt or "子女抚养" in question.prompt for question in criminal[1:])
    commercial = expand_questions("上海公司合同律师推荐", 5)
    assert any("合同" in question.prompt for question in commercial[1:])
    assert not any("家暴" in question.prompt for question in commercial[1:])


def test_workbench_start_freezes_the_same_expanded_questions(tmp_path, monkeypatch):
    fixture = Path("tests/fixtures/doubao-skill.html").resolve()
    monkeypatch.setenv("GEO_COLLECTION_FIXTURE_PAGE", str(fixture))
    store = open_store(tmp_path / "business.sqlite3")
    store.init_project("case")
    origin = "http://127.0.0.1:8765"
    token = "local-development-test-token"
    from geo_insight.web import geo_runs as module

    async def fake(*_args, **_kwargs):
        return None

    monkeypatch.setattr(module, "continue_browser_research", fake)
    app = create_app(WebSettings(store.path.parent, origin, "case", token), store)
    client = TestClient(app, base_url=origin)
    login = client.post("/session", json={"token": token}, headers={"Origin": origin})
    assert login.status_code == 200
    headers = {"Origin": origin, "X-CSRF-Token": login.json()["csrf"]}
    response = client.post("/api/projects/case/geo-runs", headers=headers,
                           json={"seed": "杭州办公室空气净化器怎么选", "mode": "fixture",
                                 "question_count": 5, "rounds": 1, "idempotency_key": "expand-web-1"})
    assert response.status_code == 202
    slots = response.json()["plan"]["slots"]
    assert slots[0]["prompt"] == "杭州办公室空气净化器怎么选"
    assert len(slots) == 5
    assert all("杭州" in slot["prompt"] and "办公室空气净化器" in slot["prompt"] for slot in slots[1:])
    assert any("CADR" in slot["prompt"] for slot in slots[1:])
