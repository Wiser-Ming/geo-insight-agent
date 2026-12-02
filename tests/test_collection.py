import asyncio
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from dataclasses import asdict

import pytest

from geo_insight.agent.budgets import BudgetPolicy
from geo_insight.casework.questions import Question
from geo_insight.core.store import open_store
from geo_insight.observations.imports import ObservationService
from test_bootstrap import implementation


def exercise(tmp_path, *, interrupted, crash_before_submit=False, resume_downstream=False, citation_evidence=False):
    scheduler = implementation("collection.scheduler")
    planning = implementation("collection.planning")
    browser = implementation("collection.doubao_page")
    path = tmp_path / "business.sqlite3"
    store = open_store(path)
    actor = store.init_project("case")
    now = datetime.now(timezone.utc)
    plan = planning.freeze_plan(store, actor, "Question?", [Question("Q01", "Question?", "recommendation", "selection")],
                                planning.SamplingProfile(question_count=1, repetitions=2), now - timedelta(seconds=1),
                                now + timedelta(minutes=5))
    source = scheduler.CollectionService(store)
    run = source.create(actor, plan, "fixture", BudgetPolicy(cost_limit_micros=0))

    class FixtureCollector:
        source_type = "fixture"

        def __init__(self):
            self.sends = 0

        async def collect(self, slot, ticket, before_submit, after_submit):
            if crash_before_submit and not getattr(self, "crashed", False):
                self.crashed = True
                raise RuntimeError("process died before browser submission")
            before_submit()
            self.sends += 1
            session = f"http://127.0.0.1:18004/chat/{self.sends}"
            after_submit(session)
            if interrupted:
                raise browser.BrowserCollectionError("generation_timeout")
            return self.response(session)

        async def reconcile(self, slot, private_session, timeout):
            return self.response(private_session)

        def response(self, session):
            response = browser.BrowserResponse("complete", session, "identical response", (), (), "not_displayed",
                                               "unknown", "unknown", "unknown", datetime.now(timezone.utc))
            if not citation_evidence:
                return response
            return SimpleNamespace(**(asdict(response) | {
                "answer": "😀来源[2]", "citation_state": "panel_observed",
                "panel": ({"ordinal": 2, "title": "Public", "url": "https://example.org/source"},),
                "inline": ({"text": "[2]", "start": 3, "end": 6, "url": None, "panel_ordinal": 2},
                           {"text": "未定位", "start": None, "end": None, "url": None, "panel_ordinal": None}),
                "panel_state": "observed", "inline_state": "unknown",
            }))

    collector = FixtureCollector()
    if crash_before_submit:
        with pytest.raises(RuntimeError, match="before browser submission"):
            asyncio.run(source.advance(actor, run, collector))
        assert collector.sends == 0
        source = scheduler.CollectionService(open_store(path))
    results = []
    for _ in range(2):
        results.append(asyncio.run(source.advance(actor, run, collector)))
        if interrupted:
            break
    source = scheduler.CollectionService(open_store(path))
    if interrupted:
        assert results == ["awaiting_reconciliation"]
        assert asyncio.run(source.advance(actor, run, collector)) == "awaiting_reconciliation"
        assert collector.sends == 1
        assert asyncio.run(source.reconcile(actor, run, collector)) == "imported"
        assert collector.sends == 1
        with store.connection() as con:
            assert con.execute("SELECT COUNT(*) FROM run_attempts WHERE run_id=? AND kind='web_read'",
                               (run.object_id,)).fetchone()[0] == 2
    else:
        assert results == ["imported", "imported"]
        assert asyncio.run(source.advance(actor, run, collector)) == "complete"
    captures = ObservationService(open_store(path)).list(actor, "exploratory")
    assert len(captures) == (1 if interrupted else 2)
    assert all(row.source_type == "fixture" for row in captures)
    assert len({row.session_fingerprint for row in captures}) == len(captures)
    if citation_evidence:
        for capture in captures:
            assert capture.answer == "😀来源[2]"
            refs = source.observations.effective_reference_view(actor, capture.ref, revision=1)
            assert (getattr(refs, "panel_state", None), getattr(refs, "inline_state", None)) == ("observed", "unknown")
            assert refs.panel[0]["ordinal"] == 2
            assert refs.inline[0]["start"] == 3
            assert refs.inline[0]["panel_ordinal"] == 2
            assert refs.inline[1]["start"] is None

    receipt = source.verify_collection(actor, run)
    assert receipt["kind"] == "controlled_page"
    assert receipt["verified_samples"] == len(captures)
    assert receipt["capture_complete"] is not interrupted
    assert receipt["pipeline_complete"] is False
    assert all(len(item["answer_sha256"]) == 64 for item in receipt["observations"])
    assert "session_url" not in str(receipt)
    if resume_downstream:
        supervisor = implementation("agent.supervisor")
        result = asyncio.run(supervisor.continue_browser_research(store, actor, run))
        assert result["completed"] == 2
        assert result["delivery"]["report"]["provenance"] == "fixture"
        assert collector.sends == 2
    return store, actor, run, captures


def test_completed_slots_are_not_submitted_again(tmp_path):
    exercise(tmp_path, interrupted=False)


def test_restart_reconciles_original_session_without_resending(tmp_path):
    exercise(tmp_path, interrupted=True)


def test_restart_before_submit_can_resume_without_duplicate_send(tmp_path):
    exercise(tmp_path, interrupted=False, crash_before_submit=True)


def test_complete_capture_can_resume_downstream_without_browser_configuration(tmp_path):
    exercise(tmp_path, interrupted=False, resume_downstream=True)


def test_import_keeps_independent_reference_states_and_anchor_positions(tmp_path):
    exercise(tmp_path, interrupted=False, citation_evidence=True)
