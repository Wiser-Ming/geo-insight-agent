from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from geo_insight.agent.events import append_event
from geo_insight.agent.run_store import RunService
from geo_insight.core.access import Actor, Ref, Role, require_role
from geo_insight.core.store import Store


@dataclass(frozen=True)
class Lease:
    run: Ref
    worker_id: str
    fence: int
    expires_at: str
    queued_generation: int = 0


def timestamp(now: datetime) -> str:
    if now.utcoffset() is None:
        raise ValueError("Worker time requires an offset")
    return now.astimezone(timezone.utc).isoformat()


def enqueue(store: Store, actor: Actor, run: Ref) -> None:
    require_role(actor, Role.OPERATOR)
    RunService(store).input_snapshot(actor, run)
    with store.transaction() as con:
        row = con.execute("INSERT INTO worker_queue (project_id, run_id, created_at) VALUES (?, ?, ?) ON CONFLICT DO NOTHING",
                          (run.project_id, run.object_id, timestamp(datetime.now(timezone.utc))))
        if row.rowcount:
            append_event(con, run, "worker_queued", {})


def claim_next(store: Store, worker_id: str, now: datetime, *, ttl_seconds: int = 60,
               project_id: str | None = None, run_id: str | None = None) -> Lease | None:
    if not worker_id.strip() or len(worker_id) > 128 or type(ttl_seconds) is not int or not 0 < ttl_seconds <= 3600:
        raise ValueError("Invalid worker claim")
    at = timestamp(now)
    # This application uses one local worker to keep graph effects serial.
    with store.transaction() as con:
        active = con.execute("SELECT 1 FROM worker_queue WHERE lease_until>? LIMIT 1", (at,)).fetchone()
        if active:
            return None
        row = con.execute("""SELECT * FROM worker_queue WHERE (owner IS NULL OR lease_until<=?) AND work_state='queued'
                           AND (? IS NULL OR project_id=?) AND (? IS NULL OR run_id=?)
                           ORDER BY created_at, project_id, run_id LIMIT 1""", (at, project_id, project_id, run_id, run_id)).fetchone()
        if row is None:
            return None
        expiry = timestamp(now + timedelta(seconds=ttl_seconds))
        next_fence = row["fence"] + 1
        run = Ref(row["project_id"], "run", row["run_id"], 1)
        con.execute("UPDATE worker_queue SET owner=?, lease_until=?, fence=? WHERE project_id=? AND run_id=?",
                    (worker_id, expiry, next_fence, run.project_id, run.object_id))
        append_event(con, run, "worker_lease", {"fence": next_fence})
        return Lease(run, worker_id, next_fence, expiry, row["queued_generation"])


def check_lease(con, lease: Lease, now: datetime):
    row = con.execute("SELECT * FROM worker_queue WHERE project_id=? AND run_id=?",
                      (lease.run.project_id, lease.run.object_id)).fetchone()
    if (row is None or lease.run.kind != "run" or lease.run.revision != 1 or row["owner"] != lease.worker_id
        or row["fence"] != lease.fence or row["lease_until"] != lease.expires_at or lease.expires_at <= timestamp(now)):
        raise PermissionError("Worker lease is expired or no longer current")
    return row


def release(store: Store, lease: Lease, now: datetime, *, state: str = "queued") -> None:
    if state not in {"queued", "blocked", "done"}:
        raise ValueError("Invalid worker result state")
    with store.transaction() as con:
        row = check_lease(con, lease, now)
        if row["queued_generation"] != lease.queued_generation:
            state = "queued"
        con.execute("UPDATE worker_queue SET owner=NULL, lease_until=NULL, work_state=? WHERE project_id=? AND run_id=?",
                    (state, lease.run.project_id, lease.run.object_id))


def leased_store(store: Store, lease: Lease) -> Store:
    def fence(con):
        check_lease(con, lease, datetime.now(timezone.utc))

    return Store(store.path, transaction_guard=fence)
