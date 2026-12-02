from dataclasses import dataclass
from datetime import datetime
from hashlib import file_digest
import json
from pathlib import Path

from geo_insight.agent.events import append_event
from geo_insight.core.access import Actor, Ref, Role, require_project, require_role
from geo_insight.core.store import Store
from geo_insight.worker.leases import Lease, check_lease


@dataclass(frozen=True)
class ResumeDecision:
    state: str
    cursor: int
    replayed_effects: tuple[str, ...]
    unsettled_attempts: tuple[str, ...]


@dataclass(frozen=True)
class IntegrityCheck:
    missing: tuple[str, ...]
    changed: tuple[str, ...]
    unexpected: tuple[str, ...]


def record_effect(store: Store, actor: Actor, lease: Lease, operation: str, data: dict, now: datetime) -> int:
    require_project(actor, lease.run.project_id)
    require_role(actor, Role.OPERATOR)
    if not operation.strip() or len(operation) > 128:
        raise ValueError("Invalid worker effect identity")
    payload = json.dumps(data, ensure_ascii=False, sort_keys=True)
    if len(payload.encode()) > 64 * 1024:
        raise ValueError("Worker effect exceeds size limit")
    identity = (lease.run.project_id, lease.run.object_id)
    with store.transaction() as con:
        check_lease(con, lease, now)
        earlier = con.execute("SELECT effect_seq, payload FROM worker_effects WHERE project_id=? AND run_id=? AND action_id=?",
                              (*identity, operation)).fetchone()
        if earlier:
            if earlier["payload"] != payload:
                raise ValueError("Worker effect identity conflict")
            return earlier["effect_seq"]
        index = con.execute("SELECT COALESCE(MAX(effect_seq),0)+1 FROM worker_effects WHERE project_id=? AND run_id=?",
                            identity).fetchone()[0]
        con.execute("INSERT INTO worker_effects VALUES (?, ?, ?, ?, ?)", (*identity, operation, index, payload))
        append_event(con, lease.run, "worker_effect_recorded", {"action_id": operation, "effect_seq": index})
        return index


def reconcile(store: Store, actor: Actor, run: Ref, lease: Lease, now: datetime,
              checkpoint_cursor: int | None = None) -> ResumeDecision:
    require_project(actor, run.project_id)
    require_role(actor, Role.OPERATOR)
    if lease.run != run or (checkpoint_cursor is not None and (type(checkpoint_cursor) is not int or checkpoint_cursor < 0)):
        raise ValueError("Invalid run or checkpoint cursor")
    key = (run.project_id, run.object_id)
    with store.transaction() as con:
        active = check_lease(con, lease, now)
        cursor = active["cursor"] if checkpoint_cursor is None else checkpoint_cursor
        maximum = con.execute("SELECT COALESCE(MAX(effect_seq),0) FROM worker_effects WHERE project_id=? AND run_id=?",
                              key).fetchone()[0]
        if cursor > maximum:
            return ResumeDecision("checkpoint_ahead", cursor, (), ())
        open_calls = tuple(row["action_id"] for row in con.execute(
            "SELECT action_id FROM run_attempts WHERE project_id=? AND run_id=? AND state IN ('started','unknown') ORDER BY action_id", key))
        if open_calls:
            return ResumeDecision("wait_for_reconciliation", cursor, (), open_calls)
        effects = tuple(row["action_id"] for row in con.execute(
            "SELECT action_id FROM worker_effects WHERE project_id=? AND run_id=? AND effect_seq>? ORDER BY effect_seq",
            (*key, cursor)))
        return ResumeDecision("resume", maximum, effects, ())


def acknowledge_effects(store: Store, actor: Actor, lease: Lease, cursor: int, now: datetime) -> None:
    require_project(actor, lease.run.project_id)
    require_role(actor, Role.OPERATOR)
    key = (lease.run.project_id, lease.run.object_id)
    with store.transaction() as con:
        active = check_lease(con, lease, now)
        maximum = con.execute("SELECT COALESCE(MAX(effect_seq),0) FROM worker_effects WHERE project_id=? AND run_id=?",
                              key).fetchone()[0]
        if type(cursor) is not int or not active["cursor"] <= cursor <= maximum:
            raise ValueError("Invalid persisted worker cursor")
        if cursor > active["cursor"]:
            con.execute("UPDATE worker_queue SET cursor=? WHERE project_id=? AND run_id=?", (cursor, *key))
            append_event(con, lease.run, "worker_reconciled", {"cursor": cursor})


def backup_manifest(directory: Path) -> dict[str, str]:
    root = directory.resolve(strict=True)
    results = {}
    for path in sorted(root.rglob("*")):
        if path.is_symlink() or not path.is_file() or not path.resolve().is_relative_to(root):
            continue
        with path.open("rb") as stream:
            results[path.relative_to(root).as_posix()] = file_digest(stream, "sha256").hexdigest()
    return results


def check_backup(directory: Path, manifest: dict[str, str]) -> IntegrityCheck:
    actual = backup_manifest(directory)
    return IntegrityCheck(tuple(sorted(manifest.keys() - actual.keys())),
                          tuple(sorted(key for key in actual.keys() & manifest.keys() if actual[key] != manifest[key])),
                          tuple(sorted(actual.keys() - manifest.keys())))
