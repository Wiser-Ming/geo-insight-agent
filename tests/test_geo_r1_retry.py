import asyncio
from datetime import datetime, timedelta, timezone
import json
from uuid import uuid4

import pytest

from geo_insight.agent.budgets import BudgetPolicy
from geo_insight.casework.questions import Question
from geo_insight.collection import doubao_page, planning
from geo_insight.collection.scheduler import CollectionService, _approval_digest
from geo_insight.core.access import Ref
from geo_insight.core.store import open_store
from test_collection_approval import _permission
from test_imports import project  # noqa: F401 - re-exported pytest fixture

PROMPT = "成都离婚律师推荐"


class FlakyCollector:
    source_type = "consumer_web"

    def __init__(self, failures: int = 0, tag: str | None = None):
        self.sends = 0
        self.failures = failures
        self.tag = tag or uuid4().hex[:8]

    async def collect(self, slot, ticket, before_submit, after_submit):
        if self.failures:
            self.failures -= 1
            raise doubao_page.BrowserCollectionError("page_interaction_failed")
        before_submit(None)
        self.sends += 1
        session = f"https://www.doubao.com/chat/{self.tag}{slot.position}{self.sends}"
        after_submit(session)
        return doubao_page.BrowserResponse("complete", session, "稳定回答", (), (), "not_displayed",
                                           "unknown", "unknown", "unknown", datetime.now(timezone.utc))

    async def reconcile(self, slot, private_session, timeout):
        return doubao_page.BrowserResponse("complete", private_session, "稳定回答", (), (), "not_displayed",
                                           "unknown", "unknown", "unknown", datetime.now(timezone.utc))


def _plan(store, actor, now, *, start=None, end=None, repetitions=2):
    return planning.freeze_plan(
        store, actor, PROMPT, [Question("Q01", PROMPT, "recommendation", "选择律师")],
        planning.SamplingProfile(question_count=1, repetitions=repetitions),
        start or (now - timedelta(seconds=5)), end or (now + timedelta(minutes=20)),
    )


def _create(store, actor, now, permission, *, start=None, end=None):
    service = CollectionService(store, permission)
    run = service.create(actor, _plan(store, actor, now, start=start, end=end), "browser_live",
                         BudgetPolicy(cost_limit_micros=0))
    return service, run


def _exhaust_one_slot(store, actor, now, permission):
    service, run = _create(store, actor, now, permission)
    flaky = FlakyCollector(failures=2)
    assert asyncio.run(service.advance(actor, run, FlakyCollector())) == "imported"
    assert asyncio.run(service.advance(actor, run, flaky)) == "retryable"
    assert asyncio.run(service.advance(actor, run, flaky)) == "failed"
    assert asyncio.run(service.advance(actor, run, flaky)) == "complete"
    detail = service.status(actor, run)
    assert detail["sampling"]["state"] == "partial" and detail["sampling"]["imported"] == 1
    return service, run


def test_exhausted_partial_run_retries_only_the_failed_slot_once(project):
    store, actor, _ = project
    now = datetime.now(timezone.utc)
    first = _permission(now, slots=2)
    service, run = _exhaust_one_slot(store, actor, now, first)
    before = service.status(actor, run)
    run_policy = before["plan"]["digest"]
    imported_slot = next(slot for slot in before["slots"] if slot["state"] == "imported")

    renewed = _permission(now, approval="approval-b", slots=2)
    digest = service.renew_approval(actor, run, renewed, expected_digest=_approval_digest(first))
    assert digest == _approval_digest(renewed)
    recovered = CollectionService(store, renewed)
    outcome = recovered.retry_failed(actor, run)
    recoverable_ids = [slot["slot_id"] for slot in before["slots"]
                       if slot["state"] in {"failed", "retryable"} and slot["observation_id"] is None]
    assert outcome == {"state": "running", "released_slots": recoverable_ids}
    success = FlakyCollector()
    assert asyncio.run(recovered.advance(actor, run, success)) == "imported"
    assert success.sends == 1
    after = recovered.status(actor, run)
    assert after["sampling"]["state"] == "complete" and after["run_id"] == before["run_id"]
    assert after["plan"]["digest"] == run_policy
    kept = next(slot for slot in after["slots"] if slot["slot_id"] == imported_slot["slot_id"])
    assert kept["state"] == "imported" and kept["observation_id"] == imported_slot["observation_id"]
    assert sum(slot["state"] == "imported" for slot in after["slots"]) == 2


def test_retry_is_refused_when_nothing_is_recoverable(project):
    store, actor, _ = project
    now = datetime.now(timezone.utc)
    permission = _permission(now, slots=2)
    service, run = _create(store, actor, now, permission)
    collector = FlakyCollector()
    assert asyncio.run(service.advance(actor, run, collector)) == "imported"
    assert asyncio.run(service.advance(actor, run, collector)) == "imported"
    assert asyncio.run(service.advance(actor, run, collector)) == "complete"
    assert service.retry_failed(actor, run) == {"state": "blocked", "reason": "no_retryable_slots"}
    with pytest.raises(ValueError, match="without retryable slots"):
        service.renew_approval(actor, run, _permission(now, approval="approval-c", slots=2))

    cancelled = CollectionService(store, permission)
    other_service, other = _create(store, actor, now, permission)
    other_service.control(actor, other, "cancel")
    with pytest.raises(ValueError, match="Cancelled"):
        other_service.retry_failed(actor, other)
    assert cancelled.status(actor, run)["state"] == "complete"


def test_web_retry_failed_route_recovers_once(project, monkeypatch, tmp_path):
    from dataclasses import asdict

    from geo_insight.web import geo_runs as module
    from test_web_case import PREFIX
    from test_web_delivery_flow import _client

    store, actor, _ = project
    now = datetime.now(timezone.utc)
    first = _permission(now, slots=2)
    service, run = _exhaust_one_slot(store, actor, now, first)
    renewed = _permission(now, approval="approval-b", slots=2)
    service.renew_approval(actor, run, renewed, expected_digest=_approval_digest(first))
    config = tmp_path / "browser.json"
    permission = asdict(renewed)
    permission["valid_from"] = renewed.valid_from.isoformat()
    permission["valid_until"] = renewed.valid_until.isoformat()
    selectors = {"new_conversation": "#new", "editor": "#question", "send": "#send", "question": "#prompt",
                 "answer": "#answer", "generating": "#generating", "completed": "#completed", "login": "#login",
                 "blocked": "#blocked", "panel": "#panel", "inline": "a[href]", "account_identity": "#account"}
    config.write_text(json.dumps({"permission": permission, "selectors": selectors}), encoding="utf-8")
    monkeypatch.setenv("GEO_COLLECTION_BROWSER_CONFIG", str(config))
    dispatched = []

    async def fake(store_, actor_, run_, **kwargs):
        dispatched.append(run_.object_id)

    monkeypatch.setattr(module, "continue_browser_research", fake)
    client, headers = _client(store)
    route = f"{PREFIX}/geo-runs/{run.object_id}/actions"
    response = client.post(route, headers=headers, json={"action": "retry-failed"})
    assert response.status_code == 200 and dispatched == [run.object_id]
    assert response.json()["state"] == "running"

    complete_service, complete = _create(store, actor, now, renewed)
    collector = FlakyCollector()
    assert asyncio.run(complete_service.advance(actor, complete, collector)) == "imported"
    assert asyncio.run(complete_service.advance(actor, complete, collector)) == "imported"
    assert asyncio.run(complete_service.advance(actor, complete, collector)) == "complete"
    blocked = client.post(f"{PREFIX}/geo-runs/{complete.object_id}/actions", headers=headers,
                          json={"action": "retry-failed"})
    assert blocked.status_code == 409 and "no_retryable_slots" in blocked.json()["detail"]


def test_retry_outside_the_frozen_window_or_without_approval_is_blocked(project):
    store, actor, _ = project
    now = datetime.now(timezone.utc)
    permission = _permission(now, slots=2)
    service, run = _create(store, actor, now, permission,
                           start=now - timedelta(hours=2), end=now - timedelta(hours=1))
    with store.transaction() as con:
        con.execute("UPDATE collection_slots SET state='failed', failure='page_interaction_failed' "
                    "WHERE project_id=? AND run_id=?", (actor.project_id, run.object_id))
        con.execute("UPDATE collection_runs SET state='complete' WHERE project_id=? AND run_id=?",
                    (actor.project_id, run.object_id))
    assert service.retry_failed(actor, run) == {"state": "blocked", "reason": "outside_sampling_window"}

    live_service, live = _create(store, actor, now, permission)
    with store.transaction() as con:
        con.execute("UPDATE collection_slots SET state='failed', failure='page_interaction_failed' "
                    "WHERE project_id=? AND run_id=?", (actor.project_id, live.object_id))
        con.execute("UPDATE collection_runs SET state='complete' WHERE project_id=? AND run_id=?",
                    (actor.project_id, live.object_id))
    assert CollectionService(store, None).retry_failed(actor, live) == {"state": "blocked",
                                                                       "reason": "approval_required"}
