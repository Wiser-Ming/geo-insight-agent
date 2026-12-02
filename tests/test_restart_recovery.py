from datetime import datetime, timedelta, timezone
import subprocess
import sys

import pytest

from test_bootstrap import implementation
from test_run_budget import setup_budget


def test_crash_after_business_commit_resumes_without_duplicate(tmp_path):
    b, runs, actor, snapshot = setup_budget(tmp_path)
    leases = implementation("worker.leases")
    recovery = implementation("worker.recovery")
    ref = runs.create_run(actor, snapshot, b.BudgetPolicy())
    leases.enqueue(runs.store, actor, ref)
    now = datetime.now(timezone.utc)
    script = """
import os, sys
from datetime import datetime
from pathlib import Path
from geo_insight.core.store import open_store
from geo_insight.worker.leases import claim_next
from geo_insight.worker.recovery import record_effect
store = open_store(Path(sys.argv[1]))
stamp = datetime.fromisoformat(sys.argv[2])
lease = claim_next(store, 'worker-before-crash', stamp, ttl_seconds=1)
record_effect(store, store.local_actor('case'), lease, 'article-write', {'saved': True}, stamp)
os._exit(7)
"""
    result = subprocess.run([sys.executable, "-c", script, str(runs.store.path), now.isoformat()], check=False)
    assert result.returncode == 7
    resumed_at = now + timedelta(seconds=2)
    new = leases.claim_next(runs.store, "worker-after-crash", resumed_at)
    decision = recovery.reconcile(runs.store, actor, ref, new, resumed_at)
    assert decision.state == "resume" and decision.replayed_effects == ("article-write",)
    assert recovery.record_effect(runs.store, actor, new, "article-write", {"saved": True}, resumed_at) == 1
    assert recovery.reconcile(runs.store, actor, ref, new, resumed_at).replayed_effects == ("article-write",)
    recovery.acknowledge_effects(runs.store, actor, new, 1, resumed_at)
    assert recovery.reconcile(runs.store, actor, ref, new, resumed_at).replayed_effects == ()


def test_interrupted_remote_attempt_retains_reservation(tmp_path):
    b, runs, actor, snapshot = setup_budget(tmp_path)
    leases = implementation("worker.leases")
    recovery = implementation("worker.recovery")
    ref = runs.create_run(actor, snapshot, b.BudgetPolicy())
    runs.admit_tasks(actor, ref, ("external",))
    ticket = runs.reserve(actor, ref, b.AttemptRequest("sent", "external", "model", "model", 99))
    assert runs.authorize_attempt(actor, ticket)
    leases.enqueue(runs.store, actor, ref)
    stamp = datetime.now(timezone.utc)
    lease = leases.claim_next(runs.store, "recovery", stamp)
    decision = recovery.reconcile(runs.store, actor, ref, lease, stamp)
    assert decision.state == "wait_for_reconciliation" and decision.unsettled_attempts == ("sent",)
    assert not runs.authorize_attempt(actor, ticket)


def test_review_committed_before_resume_and_stale_lease(tmp_path):
    b, runs, actor, snapshot = setup_budget(tmp_path)
    leases = implementation("worker.leases")
    recovery = implementation("worker.recovery")
    ref = runs.create_run(actor, snapshot, b.BudgetPolicy())
    leases.enqueue(runs.store, actor, ref)
    now = datetime.now(timezone.utc)
    old = leases.claim_next(runs.store, "old", now, ttl_seconds=1)
    assert recovery.record_effect(runs.store, actor, old, "professional-review", {"record_id": "example"}, now) == 1
    later = now + timedelta(seconds=2)
    new = leases.claim_next(runs.store, "replacement", later)
    assert new.fence > old.fence
    with pytest.raises(PermissionError, match="lease"):
        recovery.record_effect(runs.store, actor, old, "other", {}, later)
    assert recovery.reconcile(runs.store, actor, ref, new, later).replayed_effects == ("professional-review",)


def test_stale_worker_cannot_write_graph_events_or_checkpoint(tmp_path):
    b, runs, actor, snapshot = setup_budget(tmp_path)
    leases = implementation("worker.leases")
    checkpoints = implementation("worker.checkpoints")
    queue_run = runs.create_run(actor, snapshot, b.BudgetPolicy())
    leases.enqueue(runs.store, actor, queue_run)
    now = datetime.now(timezone.utc)
    old = leases.claim_next(runs.store, "old-worker", now, ttl_seconds=1)
    leases.claim_next(runs.store, "replacement-worker", now + timedelta(seconds=2))
    stale_store = leases.leased_store(runs.store, old)
    from geo_insight.agent.run_store import RunService
    with pytest.raises(PermissionError, match="lease"):
        RunService(stale_store).admit_tasks(actor, queue_run, ("should-not-exist",))
    with checkpoints.open_checkpointer(tmp_path / "checkpoint.sqlite3", mutation_guard=stale_store.transaction) as saver:
        with pytest.raises(PermissionError, match="lease"):
            saver.put({}, {}, {}, {})
    assert not any(item.kind == "task_admitted" for item in runs.event_page(actor, queue_run, 0, 100))


def test_missing_effect_and_backup_integrity_mark_affected_records(tmp_path):
    b, runs, actor, snapshot = setup_budget(tmp_path)
    leases = implementation("worker.leases")
    recovery = implementation("worker.recovery")
    ref = runs.create_run(actor, snapshot, b.BudgetPolicy())
    leases.enqueue(runs.store, actor, ref)
    now = datetime.now(timezone.utc)
    lease = leases.claim_next(runs.store, "worker", now)
    assert recovery.reconcile(runs.store, actor, ref, lease, now, 4).state == "checkpoint_ahead"
    objects = tmp_path / "archive"
    objects.mkdir()
    first = objects / "first"
    first.write_bytes(b"known fixture")
    checksums = recovery.backup_manifest(objects)
    first.write_bytes(b"changed fixture")
    (objects / "orphan").write_bytes(b"unregistered fixture")
    failed = recovery.check_backup(objects, checksums)
    assert failed.changed == ("first",) and failed.unexpected == ("orphan",)
