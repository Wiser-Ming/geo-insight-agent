import asyncio
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json

import pytest

from geo_insight.agent.budgets import BudgetPolicy
from geo_insight.casework.questions import Question, QuestionService
from geo_insight.collection import doubao_page, planning
from geo_insight.collection.capability import BrowserPermission
from geo_insight.collection.scheduler import CollectionService, _approval_digest
from geo_insight.core.access import Ref
from geo_insight.core.store import open_store
from test_imports import project  # noqa: F401 - re-exported pytest fixture


PROMPT = "成都离婚律师推荐"


class FakeCollector:
    source_type = "consumer_web"

    def __init__(self, on_before=None):
        self.sends = 0
        self.on_before = on_before

    async def collect(self, slot, ticket, before_submit, after_submit):
        if self.on_before is not None:
            self.on_before()
        before_submit(None)
        self.sends += 1
        session = f"https://www.doubao.com/chat/{1000 + self.sends}"
        after_submit(session)
        return doubao_page.BrowserResponse("complete", session, "稳定回答", (), (), "not_displayed",
                                           "unknown", "unknown", "unknown", datetime.now(timezone.utc))

    async def reconcile(self, slot, private_session, timeout):
        return doubao_page.BrowserResponse("complete", private_session, "稳定回答", (), (), "not_displayed",
                                           "unknown", "unknown", "unknown", datetime.now(timezone.utc))


def _permission(now, *, approval="approval-a", alias="geo-research", slots=1, identity=True):
    return BrowserPermission(
        "case", alias, approval, now - timedelta(minutes=1), now + timedelta(hours=1), slots, 0.001,
        account_identity_sha256=sha256(b"visible-account").hexdigest() if identity else None,
    )


def _plan(store, actor, now):
    return planning.freeze_plan(
        store, actor, PROMPT, [Question("Q01", PROMPT, "recommendation", "选择律师")],
        planning.SamplingProfile(question_count=1, repetitions=1), now - timedelta(seconds=5),
        now + timedelta(minutes=20),
    )


def _run(store, actor, now, permission, *, name=None):
    service = CollectionService(store, permission)
    run = service.create(actor, _plan(store, actor, now), "browser_live", BudgetPolicy(cost_limit_micros=0))
    return service, run


def _record_intent(store, actor, run, permission, *, intent_at, legacy_digest=False):
    digest = _approval_digest(permission)
    with store.transaction() as con:
        con.execute(
            """UPDATE collection_slots SET state='awaiting_reconciliation', intent_at=?,
                   intent_approval_digest=?, intent_account_alias=? WHERE project_id=? AND run_id=?""",
            (intent_at.isoformat(), None if legacy_digest else digest,
             None if legacy_digest else permission.account_alias, actor.project_id, run.object_id))


def _slot(store, actor, run):
    with store.connection() as con:
        return dict(con.execute("SELECT * FROM collection_slots WHERE project_id=? AND run_id=?",
                                (actor.project_id, run.object_id)).fetchone())


def test_consumed_quota_is_not_released_by_a_renewal(tmp_path, project):
    store, actor, _ = project
    now = datetime.now(timezone.utc)
    first = _permission(now, slots=1)
    _, run1 = _run(store, actor, now, first, name="run-1")
    _record_intent(store, actor, run1, first, intent_at=now - timedelta(minutes=5))

    service, run2 = _run(store, actor, now, first, name="run-2")
    collector = FakeCollector()
    assert asyncio.run(service.advance(actor, run2, collector)) == "awaiting_operator"
    assert collector.sends == 0
    assert _slot(store, actor, run2)["state"] == "awaiting_operator"

    renewed = _permission(now, approval="approval-b", slots=1)
    digest = service.renew_approval(actor, run2, renewed, expected_digest=_approval_digest(first))
    assert digest == _approval_digest(renewed)
    renewed_service = CollectionService(store, renewed)
    assert asyncio.run(renewed_service.advance(actor, run2, collector)) == "imported"
    assert collector.sends == 1
    with store.connection() as con:
        history = con.execute("SELECT intent_approval_digest FROM collection_slots WHERE project_id=? AND run_id=?",
                              (actor.project_id, run1.object_id)).fetchone()[0]
    assert history == _approval_digest(first)


def test_legacy_intent_without_a_digest_still_consumes_quota(tmp_path, project):
    store, actor, _ = project
    now = datetime.now(timezone.utc)
    permission = _permission(now, slots=1)
    _, run1 = _run(store, actor, now, permission, name="run-1")
    _record_intent(store, actor, run1, permission, intent_at=now - timedelta(minutes=5), legacy_digest=True)
    service, run2 = _run(store, actor, now, permission, name="run-2")
    collector = FakeCollector()
    assert asyncio.run(service.advance(actor, run2, collector)) == "awaiting_operator"
    assert collector.sends == 0


def test_permission_without_submission_cap_can_collect_across_runs(project):
    store, actor, _ = project
    now = datetime.now(timezone.utc)
    permission = _permission(now, slots=None)
    service, first = _run(store, actor, now, permission)
    _record_intent(store, actor, first, permission, intent_at=now - timedelta(minutes=5))
    _, second = _run(store, actor, now, permission)
    collector = FakeCollector()
    assert service.remaining_submissions(actor) is None
    assert asyncio.run(service.advance(actor, second, collector)) == "imported"
    assert collector.sends == 1
    assert _slot(store, actor, second)["intent_approval_digest"] == _approval_digest(permission)


def test_renewal_requires_the_expected_previous_approval(tmp_path, project):
    store, actor, _ = project
    now = datetime.now(timezone.utc)
    permission = _permission(now)
    service, run = _run(store, actor, now, permission)
    renewed = _permission(now, approval="approval-b")
    with pytest.raises(ValueError, match="changed since it was read"):
        service.renew_approval(actor, run, renewed, expected_digest="0" * 64)
    digest = service.renew_approval(actor, run, renewed, expected_digest=_approval_digest(permission))
    with pytest.raises(ValueError, match="changed since it was read"):
        service.renew_approval(actor, run, _permission(now, approval="approval-c"),
                               expected_digest=_approval_digest(permission))
    assert digest == _approval_digest(renewed)


def test_account_switch_is_rejected_after_a_submission_intent(tmp_path, project):
    store, actor, _ = project
    now = datetime.now(timezone.utc)
    permission = _permission(now)
    service, run = _run(store, actor, now, permission)
    _record_intent(store, actor, run, permission, intent_at=now - timedelta(minutes=5))
    with pytest.raises(ValueError, match="different browser account"):
        service.renew_approval(actor, run, _permission(now, alias="another-account"))


def test_old_call_after_renewal_sends_nothing(tmp_path, project):
    store, actor, _ = project
    now = datetime.now(timezone.utc)
    first = _permission(now, approval="approval-a")
    service, run = _run(store, actor, now, first)
    renewed = _permission(now, approval="approval-b")

    collector = FakeCollector(on_before=lambda: service.renew_approval(
        actor, run, renewed, expected_digest=_approval_digest(first)))
    assert asyncio.run(service.advance(actor, run, collector)) == "awaiting_operator"
    assert collector.sends == 0
    slot = _slot(store, actor, run)
    assert slot["failure"] == "permission_or_control" and slot["intent_at"] is None
    with store.connection() as con:
        run_row = con.execute("SELECT approval_digest FROM collection_runs WHERE project_id=? AND run_id=?",
                              (actor.project_id, run.object_id)).fetchone()
    assert run_row["approval_digest"] == _approval_digest(renewed)


def test_reopening_the_database_keeps_intent_columns_and_history(tmp_path):
    store = open_store(tmp_path / "business.sqlite3")
    actor = store.init_project("case")
    now = datetime.now(timezone.utc)
    permission = _permission(now)
    _, run = _run(store, actor, now, permission)
    _record_intent(store, actor, run, permission, intent_at=now - timedelta(minutes=5))
    reopened = open_store(store.path)
    open_store(store.path)
    with reopened.connection() as con:
        columns = {row[1] for row in con.execute("PRAGMA table_info(collection_slots)")}
        assert {"intent_approval_digest", "intent_account_alias"} <= columns
        row = con.execute("SELECT intent_approval_digest, intent_account_alias FROM collection_slots "
                          "WHERE project_id=? AND run_id=?", (actor.project_id, run.object_id)).fetchone()
    assert row["intent_approval_digest"] == _approval_digest(permission)
    assert row["intent_account_alias"] == permission.account_alias


def test_new_grant_does_not_spend_prior_window_unbound_intent(tmp_path, project):
    store, actor, _ = project
    now = datetime.now(timezone.utc)
    historical = _permission(now, approval="earlier-grant", slots=1)
    _, first = _run(store, actor, now, historical)
    _record_intent(store, actor, first, historical, intent_at=now - timedelta(hours=2), legacy_digest=True)
    new = _permission(now, approval="new-grant", slots=1)
    service, run = _run(store, actor, now, new)
    collector = FakeCollector()
    assert asyncio.run(service.advance(actor, run, collector)) == "imported"
    assert collector.sends == 1


def test_unbound_slot_can_be_closed_without_returning_its_submission_quota(tmp_path, project):
    store, actor, _ = project
    now = datetime.now(timezone.utc)
    permission = _permission(now, slots=1)
    service, first = _run(store, actor, now, permission)
    _record_intent(store, actor, first, permission, intent_at=now - timedelta(minutes=5))
    service.close_unbound_slot(actor, first)
    closed = _slot(store, actor, first)
    assert closed["state"] == "failed" and closed["intent_at"]
    service, second = _run(store, actor, now, permission)
    collector = FakeCollector()
    assert asyncio.run(service.advance(actor, second, collector)) == "awaiting_operator"
    assert collector.sends == 0


def test_partial_finish_preserves_verified_members_and_existing_intent(tmp_path, project):
    store, actor, _ = project
    now = datetime.now(timezone.utc)
    grant = _permission(now, slots=3)
    service = CollectionService(store, grant)
    plan = planning.freeze_plan(
        store, actor, PROMPT, [Question("Q01", PROMPT, "recommendation", "选择律师")],
        planning.SamplingProfile(question_count=1, repetitions=3), now - timedelta(seconds=1),
        now + timedelta(minutes=20),
    )
    run = service.create(actor, plan, "browser_live", BudgetPolicy(cost_limit_micros=0))
    collector = FakeCollector()
    assert asyncio.run(service.advance(actor, run, collector)) == "imported"
    with store.transaction() as con:
        con.execute("""UPDATE collection_slots SET state='awaiting_reconciliation', intent_at=?,
            intent_approval_digest=? WHERE project_id=? AND run_id=? AND position=2""",
                    (now.isoformat(), _approval_digest(grant), actor.project_id, run.object_id))
    service.finish_partial(actor, run)
    detail = service.status(actor, run)
    assert detail["state"] == "complete" and detail["sampling"]["state"] != "complete"
    assert [row["state"] for row in detail["slots"]] == ["imported", "awaiting_reconciliation", "cancelled"]
    assert service.remaining_submissions(actor) == 1
