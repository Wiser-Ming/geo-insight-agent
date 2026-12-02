import asyncio
from dataclasses import asdict
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path

from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver

from geo_insight.agent import supervisor
from geo_insight.agent.budgets import BudgetPolicy
from geo_insight.analytics.extraction import ExtractionReview, ExtractionService
from geo_insight.analytics.metrics import MetricService
from geo_insight.casework.questions import Question
from geo_insight.collection import doubao_page, planning, scheduler
from geo_insight.core.access import Actor, Ref, Role
from geo_insight.core.store import open_store
from geo_insight.delivery.report_revisions import DeliveryRevisionService


class ControlledFixtureCollector:
    source_type = "fixture"

    def __init__(self, interrupt_at: int | None = None):
        self.sends = 0
        self.interrupt_at = interrupt_at

    def response(self, session: str) -> doubao_page.BrowserResponse:
        return doubao_page.BrowserResponse("complete", session, "identical response", (), (), "not_displayed",
                                           "unknown", "unknown", "unknown", datetime.now(timezone.utc))

    async def collect(self, slot, ticket, before_submit, after_submit):
        before_submit()
        self.sends += 1
        session = f"http://127.0.0.1:18004/chat/{self.sends}"
        after_submit(session)
        if self.interrupt_at is not None and self.sends == self.interrupt_at:
            self.interrupt_at = None
            raise doubao_page.BrowserCollectionError("generation_timeout")
        return self.response(session)

    async def reconcile(self, slot, private_session, timeout):
        return self.response(private_session)


def _run_fixture(tmp_path: Path, collector: ControlledFixtureCollector, *, repetitions: int = 2):
    store = open_store(tmp_path / "business.sqlite3")
    actor = store.init_project("case")
    now = datetime.now(timezone.utc)
    plan = planning.freeze_plan(
        store, actor, "Question?", [Question("Q01", "Question?", "recommendation", "selection")],
        planning.SamplingProfile(question_count=1, repetitions=repetitions), now - timedelta(seconds=1),
        now + timedelta(minutes=5),
    )
    service = scheduler.CollectionService(store)
    run = service.create(actor, plan, "fixture", BudgetPolicy(cost_limit_micros=0))
    return store, actor, service, run, collector


async def _first_pass(tmp_path, store, actor, service, run, collector) -> dict:
    async with AsyncSqliteSaver.from_conn_string(str(tmp_path / "collection-checkpoints.sqlite3")) as saver:
        graph = supervisor.build_supervisor(store, service, actor, collector, saver)
        return await graph.ainvoke({"run_id": run.object_id},
                                   {"configurable": {"thread_id": run.object_id}, "recursion_limit": 12})


def _attempt_count(store, actor, run) -> int:
    with store.connection() as con:
        return con.execute("SELECT COUNT(*) FROM run_attempts WHERE project_id=? AND run_id=?",
                           (actor.project_id, run.object_id)).fetchone()[0]


def test_partial_sampling_gets_a_phase_report_and_a_new_snapshot_invalidates_it(tmp_path):
    collector = ControlledFixtureCollector(interrupt_at=2)
    store, actor, service, run, collector = _run_fixture(tmp_path, collector)
    first = asyncio.run(_first_pass(tmp_path, store, actor, service, run, collector))
    detail = service.status(actor, run)
    assert detail["sampling"]["state"] == "partial"
    assert first["stage"] == "partial_metrics"
    assert detail["research"] and detail["delivery"]
    assert detail["delivery"]["state"] == "partial"
    assert detail["delivery"]["report"]["status"]["publishability"] == "not_publishable"
    assert detail["delivery"]["report"]["release_state"] == "research_only"
    old_snapshot = detail["research"]["snapshot"]
    old_revision = detail["delivery"]["revision"]
    old_payload = detail["delivery"]

    assert asyncio.run(service.reconcile(actor, run, collector)) == "imported"
    assert asyncio.run(service.advance(actor, run, collector)) == "complete"
    second = asyncio.run(supervisor.continue_browser_research(store, actor, run))
    complete = service.status(actor, run)
    assert complete["sampling"]["state"] == "complete"
    assert second["stage"] == "metrics_ready"
    assert complete["research"]["snapshot"] != old_snapshot
    assert complete["delivery"]["revision"] == old_revision + 1
    assert complete["delivery"]["snapshot"] == complete["research"]["snapshot"]
    assert complete["delivery"]["report"]["snapshot"] == complete["research"]["snapshot"]
    assert complete["delivery"]["report"]["status"]["sampling"] == "complete"

    revisions = DeliveryRevisionService(store)
    assert revisions.read(actor, run, old_revision).payload == old_payload

    receipt = service.verify_collection(actor, run)
    assert receipt["current_snapshot"] == complete["research"]["snapshot"]
    assert receipt["metrics_verified"] and receipt["research_scope_verified"] and receipt["delivery_scope_verified"]
    assert old_snapshot["object_id"] in receipt["metric_snapshots"]

    # Replaying the same snapshot must not add report revisions, research attempts or sends.
    attempts = _attempt_count(store, actor, run)
    revisions_before = len(revisions.list(actor, run))
    replay = asyncio.run(supervisor.continue_browser_research(store, actor, run))
    assert replay["stage"] == "metrics_ready"
    assert service.status(actor, run)["research"]["snapshot"] == complete["research"]["snapshot"]
    assert service.status(actor, run)["delivery"]["revision"] == complete["delivery"]["revision"]
    assert len(revisions.list(actor, run)) == revisions_before
    assert _attempt_count(store, actor, run) == attempts
    assert collector.sends == 2


def test_approved_extraction_rejects_the_old_research_and_delivery(tmp_path):
    collector = ControlledFixtureCollector()
    store, actor, service, run, collector = _run_fixture(tmp_path, collector)
    asyncio.run(_first_pass(tmp_path, store, actor, service, run, collector))
    detail = service.status(actor, run)
    assert detail["sampling"]["state"] == "complete"
    old_snapshot = Ref(**detail["research"]["snapshot"])
    old_revision = detail["delivery"]["revision"]
    assert MetricService(store).inputs_are_current(actor, old_snapshot) is True

    extraction = ExtractionService(store)
    observation = Ref(actor.project_id, "observation", detail["slots"][0]["observation_id"], 1)
    current = extraction.current(actor, observation)
    assert current is not None and current.state == "pending_review"
    reviewer = Actor(actor.project_id, "fixture-reviewer", Role.REVIEWER)
    extraction.review_extraction(reviewer, current.ref, ExtractionReview("approve", "controlled review"))
    assert MetricService(store).inputs_are_current(actor, old_snapshot) is False

    stale = service.verify_collection(actor, run)
    assert stale["metrics_verified"] is False
    assert stale["research_scope_verified"] is False
    assert stale["delivery_scope_verified"] is False

    refreshed = asyncio.run(supervisor.continue_browser_research(store, actor, run))
    assert refreshed["stage"] == "metrics_ready"
    repaired = service.status(actor, run)
    assert repaired["research"]["snapshot"] != asdict(old_snapshot)
    assert repaired["delivery"]["snapshot"] == repaired["research"]["snapshot"]
    assert repaired["delivery"]["revision"] == old_revision + 1
    receipt = service.verify_collection(actor, run)
    assert receipt["research_scope_verified"] and receipt["delivery_scope_verified"]
    assert receipt["current_snapshot"]["object_id"] == repaired["research"]["snapshot"]["object_id"]
    old = DeliveryRevisionService(store).read(actor, run, old_revision)
    assert old.payload["snapshot"] == asdict(old_snapshot)
    assert old.payload["report"]["snapshot"] == asdict(old_snapshot)
