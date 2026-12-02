import asyncio
from dataclasses import asdict
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess
import sys
import time

import pytest

from geo_insight.agent.budgets import BudgetPolicy
from geo_insight.casework.questions import Question
from geo_insight.collection import doubao_page, planning
from geo_insight.collection.capability import BrowserPermission
from geo_insight.collection.scheduler import CollectionService, _approval_digest
from geo_insight.core.access import Ref
from geo_insight.core.store import open_store
from test_imports import project  # noqa: F401 - re-exported pytest fixture

PROMPT = "成都离婚律师推荐"
NAME = "测试机构"


class SendingCollector:
    source_type = "consumer_web"

    def __init__(self, delay: float = 0.0, timeout_after_send: bool = False, tag: str | None = None):
        self.sends = 0
        self.delay = delay
        self.timeout_after_send = timeout_after_send
        self.tag = tag or sha256(os.urandom(8)).hexdigest()[:8]

    async def collect(self, slot, ticket, before_submit, after_submit):
        if self.delay:
            time.sleep(self.delay)
        before_submit(None)
        self.sends += 1
        session = f"https://www.doubao.com/chat/{self.tag}{slot.position}{self.sends}"
        after_submit(session)
        if self.timeout_after_send:
            raise doubao_page.BrowserCollectionError("generation_timeout")
        return doubao_page.BrowserResponse("complete", session, "稳定回答", (), (), "not_displayed",
                                           "unknown", "unknown", "unknown", datetime.now(timezone.utc))

    async def reconcile(self, slot, private_session, timeout):
        return doubao_page.BrowserResponse("complete", private_session, "稳定回答", (), (), "not_displayed",
                                           "unknown", "unknown", "unknown", datetime.now(timezone.utc))


def _permission(now, *, approval="approval-a", alias="geo-research", slots=1, identity=None,
                window_minutes=30):
    return BrowserPermission(
        "case", alias, approval, now - timedelta(minutes=1), now + timedelta(minutes=window_minutes), slots, 0.001,
        account_identity_sha256=identity,
    )


def _create(store, actor, now, permission, *, window_seconds=1200, repetitions=1):
    service = CollectionService(store, permission)
    plan = planning.freeze_plan(
        store, actor, PROMPT, [Question("Q01", PROMPT, "recommendation", "选择律师")],
        planning.SamplingProfile(question_count=1, repetitions=repetitions), now - timedelta(seconds=5),
        now + timedelta(seconds=window_seconds),
    )
    run = service.create(actor, plan, "browser_live", BudgetPolicy(cost_limit_micros=0))
    return service, run


def _browser_config(path: Path, permission: BrowserPermission) -> Path:
    payload = asdict(permission)
    payload["valid_from"] = permission.valid_from.isoformat()
    payload["valid_until"] = permission.valid_until.isoformat()
    selectors = {"new_conversation": "#new", "editor": "#question", "send": "#send", "question": "#prompt",
                 "answer": "#answer", "generating": "#generating", "completed": "#completed", "login": "#login",
                 "blocked": "#blocked", "panel": "#panel", "inline": "a[href]", "account_identity": "#account"}
    path.write_text(json.dumps({"permission": payload, "selectors": selectors}), encoding="utf-8")
    return path


def _legacy_intent(store, actor, run, permission, *, provable=True):
    digest = _approval_digest(permission)
    with store.transaction() as con:
        con.execute("UPDATE collection_slots SET state='awaiting_reconciliation', intent_at=?, "
                    "intent_approval_digest=NULL, intent_account_identity_sha256=NULL "
                    "WHERE project_id=? AND run_id=?",
                    ((datetime.now(timezone.utc) - timedelta(minutes=5)).isoformat(),
                     actor.project_id, run.object_id))
        con.execute("UPDATE collection_runs SET approval_digest=?, account_alias=?, account_identity_sha256=NULL "
                    "WHERE project_id=? AND run_id=?",
                    (digest, permission.account_alias, actor.project_id, run.object_id))
        if not provable:
            con.execute("INSERT INTO run_events(project_id, run_id, seq, kind, at, data) "
                        "SELECT project_id, run_id, COALESCE(MAX(seq),0)+1, 'collection_approval_renewed', ?, '{}' "
                        "FROM run_events WHERE project_id=? AND run_id=?",
                        (datetime.now(timezone.utc).isoformat(), actor.project_id, run.object_id))


def test_legacy_intents_keep_quota_occupied_across_renewal_and_reopen(tmp_path):
    store = open_store(tmp_path / "db.sqlite3")
    actor = store.init_project("case")
    now = datetime.now(timezone.utc)
    first = _permission(now)
    service, run1 = _create(store, actor, now, first)
    _legacy_intent(store, actor, run1, first, provable=False)
    reopened = open_store(store.path)
    service = CollectionService(reopened, first)
    renewed = _permission(now, approval="approval-b")
    service.renew_approval(actor, run1, renewed, expected_digest=_approval_digest(first))
    with reopened.connection() as con:
        legacy = con.execute("SELECT COUNT(*) FROM collection_slots WHERE project_id=? AND run_id=? "
                             "AND intent_at IS NOT NULL AND intent_approval_digest IS NULL",
                             (actor.project_id, run1.object_id)).fetchone()[0]
        assert legacy == 1, "an unprovable legacy intent must stay unverified"

    run2_service, run2 = _create(reopened, actor, now, first)
    collector = SendingCollector()
    assert asyncio.run(run2_service.advance(actor, run2, collector)) == "awaiting_operator"
    assert collector.sends == 0


def test_provable_legacy_intent_is_frozen_on_reopen(tmp_path):
    store = open_store(tmp_path / "db.sqlite3")
    actor = store.init_project("case")
    now = datetime.now(timezone.utc)
    permission = _permission(now)
    service, run = _create(store, actor, now, permission)
    _legacy_intent(store, actor, run, permission, provable=True)
    reopened = open_store(store.path)
    with reopened.connection() as con:
        row = con.execute("SELECT intent_approval_digest FROM collection_slots WHERE project_id=? AND run_id=?",
                          (actor.project_id, run.object_id)).fetchone()
        events = con.execute("SELECT COUNT(*) FROM run_events WHERE project_id=? AND run_id=? "
                             "AND kind='collection_approval_renewed'",
                             (actor.project_id, run.object_id)).fetchone()[0]
    assert row["intent_approval_digest"] == _approval_digest(permission) and events == 0


def test_two_cli_renewals_share_one_current_approval(tmp_path):
    store = open_store(tmp_path / "business.sqlite3")
    actor = store.init_project("case")
    now = datetime.now(timezone.utc)
    first = _permission(now)
    service, run = _create(store, actor, now, first)
    config_b = _browser_config(tmp_path / "b.json", _permission(now, approval="approval-b"))
    config_c = _browser_config(tmp_path / "c.json", _permission(now, approval="approval-c"))
    root = Path(__file__).resolve().parents[1]
    env = {**os.environ, "PYTHONPATH": str(root / "src"), "PYTHONIOENCODING": "utf-8"}
    base = [sys.executable, "-B", "-m", "geo_insight.cli", "collect", "renew-approval",
            "--project", "case", "--data-dir", str(tmp_path), "--run", run.object_id,
            "--expected-digest", _approval_digest(first)]

    def launch(config):
        return subprocess.Popen([*base, "--browser-config", str(config)], cwd=root, env=env,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding='utf-8')

    processes = [launch(config_b), launch(config_c)]
    results = [process.communicate(timeout=60) for process in processes]
    codes = sorted(process.returncode for process in processes)
    assert codes == [0, 2], results
    with store.connection() as con:
        digest = con.execute("SELECT approval_digest FROM collection_runs WHERE project_id=? AND run_id=?",
                             (actor.project_id, run.object_id)).fetchone()[0]
    assert digest in {_approval_digest(_permission(now, approval="approval-b")),
                      _approval_digest(_permission(now, approval="approval-c"))}

    winner = config_b if digest == _approval_digest(_permission(now, approval="approval-b")) else config_c
    repeated = subprocess.run([*base, "--browser-config", str(winner)], cwd=root, env=env,
                              capture_output=True, text=True, encoding='utf-8', timeout=60)
    assert repeated.returncode == 0, repeated.stderr


def test_identity_change_is_rejected_and_blocks_reconciliation(tmp_path):
    store = open_store(tmp_path / "db.sqlite3")
    actor = store.init_project("case")
    now = datetime.now(timezone.utc)
    identity_x = sha256(b"account-x").hexdigest()
    identity_y = sha256(b"account-y").hexdigest()
    first = _permission(now, identity=identity_x)
    service, run = _create(store, actor, now, first)
    collector = SendingCollector(timeout_after_send=True)
    assert asyncio.run(service.advance(actor, run, collector)) == "awaiting_reconciliation"
    assert collector.sends == 1

    with pytest.raises(ValueError, match="visible identity"):
        service.renew_approval(actor, run, _permission(now, approval="approval-b", identity=identity_y))

    # Forge the renewed binding (as if an unverified renewal had slipped through) and confirm the
    # reconcile path refuses to navigate to the old private session.
    other = _permission(now, approval="approval-b", identity=identity_y)
    with store.transaction() as con:
        con.execute("UPDATE collection_runs SET approval_digest=?, account_alias=?, account_identity_sha256=? "
                    "WHERE project_id=? AND run_id=?",
                    (_approval_digest(other), other.account_alias, identity_y,
                     actor.project_id, run.object_id))
    navigated = []

    class TrackingCollector(SendingCollector):
        async def reconcile(self, slot, private_session, timeout):
            navigated.append(private_session)
            return await super().reconcile(slot, private_session, timeout)

    switched = CollectionService(store, other)
    assert asyncio.run(switched.reconcile(actor, run, TrackingCollector())) == "awaiting_reconciliation"
    assert navigated == []


def test_approval_deadline_crossed_by_the_intent_transaction_sends_nothing(tmp_path):
    store = open_store(tmp_path / "db.sqlite3")
    actor = store.init_project("case")
    now = datetime.now(timezone.utc)
    permission = _permission(now, identity=sha256(b"account-x").hexdigest(), window_minutes=1)
    service, run = _create(store, actor, now, permission, window_seconds=2)
    collector = SendingCollector(delay=2.5)
    outcome = asyncio.run(service.advance(actor, run, collector))
    assert outcome == "awaiting_operator"
    assert collector.sends == 0
    detail = service.status(actor, run)
    assert detail["slots"][0]["failure"] == "permission_or_control"


def test_profile_busy_is_recorded_without_a_send(tmp_path, monkeypatch):
    from geo_insight.collection.browser import BrowserManager
    from geo_insight.collection.profile_lock import ProfileLock
    from geo_insight.web import geo_runs as module
    from test_web_case import PREFIX
    from test_web_delivery_flow import _client

    store = open_store(tmp_path / "db.sqlite3")
    actor = store.init_project("case")
    now = datetime.now(timezone.utc)
    identity = sha256(b"visible-account").hexdigest()
    permission = _permission(now, identity=identity, slots=4)
    config = _browser_config(tmp_path / "browser.json", permission)
    monkeypatch.setenv("GEO_COLLECTION_BROWSER_CONFIG", str(config))
    profile = BrowserManager(store.path.parent, actor.project_id).account_profile(permission.account_alias)
    lock = ProfileLock(profile).acquire()
    try:
        client, headers = _client(store)
        response = client.post(f"{PREFIX}/geo-runs", headers=headers,
                               json={"seed": PROMPT, "question_count": 1, "rounds": 1, "mode": "browser_live",
                                     "idempotency_key": "profile-busy"})
        assert response.status_code == 202
        run_id = response.json()["run_id"]
        detail = client.get(f"{PREFIX}/geo-runs/{run_id}", headers=headers).json()
        assert detail["outcome"] == "profile_busy"
        with store.connection() as con:
            events = [json.loads(row["data"]) for row in con.execute(
                "SELECT data FROM run_events WHERE project_id=? AND run_id=? AND kind='collection_worker' "
                "ORDER BY seq", (actor.project_id, run_id))]
        assert events and events[-1]["reason"] == "profile_busy"
    finally:
        lock.release()


def test_unproven_stop_quarantines_the_session_profile(tmp_path):
    from geo_insight.collection.planning import SamplingProfile
    from geo_insight.collection.profile_lock import ProfileLock, ProfileLockError, release_quarantined
    from geo_insight.collection.skill_adapter import SkillBrowserSession
    from geo_insight.collection.skill_worker import BrowserLifecycleError

    store = open_store(tmp_path / "business.sqlite3")
    store.init_project("case")
    session = SkillBrowserSession(store, SamplingProfile())
    session._lock.acquire()
    directory = session._lock.path.with_suffix("")

    class FailingCollector:
        async def close(self):
            raise BrowserLifecycleError("browser_stop_unconfirmed")

    session.collector = FailingCollector()
    with pytest.raises(BrowserLifecycleError):
        asyncio.run(session.__aexit__(None, None, None))
    with pytest.raises(ProfileLockError, match="profile_busy"):
        ProfileLock(directory).acquire()
    assert release_quarantined(directory) is True
    with ProfileLock(directory):
        pass


def test_approval_validity_crossed_by_the_intent_transaction_sends_nothing(tmp_path):
    store = open_store(tmp_path / "db.sqlite3")
    actor = store.init_project("case")
    now = datetime.now(timezone.utc)
    permission = _permission(now, identity=sha256(b"account-x").hexdigest(), window_minutes=0.03)
    service, run = _create(store, actor, now, permission, window_seconds=60)
    collector = SendingCollector(delay=2.5)
    assert asyncio.run(service.advance(actor, run, collector)) == "awaiting_operator"
    assert collector.sends == 0
    assert service.status(actor, run)["slots"][0]["failure"] == "permission_or_control"
