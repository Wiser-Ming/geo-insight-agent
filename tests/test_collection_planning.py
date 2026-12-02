from datetime import datetime, timedelta, timezone

import pytest

from geo_insight.casework.questions import Q01_PROMPT, Question, QuestionService
from geo_insight.core.store import open_store
from test_bootstrap import implementation


def test_plan_freezes_arbitrary_seed_and_serial_independent_slots(tmp_path):
    planning = implementation("collection.planning")
    store = open_store(tmp_path / "business.sqlite3")
    actor = store.init_project("fixtures")
    seed = "杭州办公室空气净化器怎么选"
    questions = [Question("Q01", seed, "knowledge", "选择"),
                 Question("Q02", "杭州办公室空净有哪些品牌适合对比？", "recommendation", "品牌")]
    start = datetime.now(timezone.utc)
    profile = planning.SamplingProfile("快速", "unknown", "inherit", 2, 2, "Asia/Shanghai")
    plan = planning.freeze_plan(store, actor, seed, questions, profile, start, start + timedelta(minutes=5))
    assert [slot.question_id for slot in plan.slots] == ["Q01", "Q02", "Q02", "Q01"]
    assert len({slot.slot_id for slot in plan.slots}) == 4
    assert QuestionService(store).read(actor, plan.question_set).questions[0].prompt == seed
    assert planning.freeze_plan(store, actor, seed, questions, profile, start, start + timedelta(minutes=5)) == plan
    with pytest.raises(ValueError, match="seed"):
        planning.freeze_plan(store, actor, Q01_PROMPT, questions, profile, start, start + timedelta(minutes=5))
