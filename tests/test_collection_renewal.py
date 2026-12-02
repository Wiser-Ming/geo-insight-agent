from datetime import datetime, timedelta, timezone
import json

from geo_insight.collection.capability import BrowserPermission
from geo_insight.collection.scheduler import CollectionService
from geo_insight.core.access import Ref
from geo_insight.core.store import open_store


def _seed(tmp_path):
    store = open_store(tmp_path / "business.sqlite3")
    actor = store.init_project("case")
    question_set = {"project_id": "case", "kind": "question_set", "object_id": "sampling", "revision": 1}
    plan = {"question_set": question_set,
            "slots": [{"slot_id": f"s{index}", "question_id": "Q01", "prompt": "问题",
                       "round_no": 1, "position": index} for index in range(1, 5)]}
    with store.transaction() as con:
        con.execute("INSERT INTO runs(project_id, run_id, snapshot, policy, policy_digest, overrun) "
                    "VALUES (?, ?, ?, ?, ?, 0)",
                    ("case", "run-1", json.dumps(question_set), "{}", "0" * 64))
        con.execute("INSERT INTO collection_runs(project_id, run_id, plan, mode, state, approval_digest) "
                    "VALUES (?, ?, ?, ?, ?, ?)",
                    ("case", "run-1", json.dumps(plan), "browser_live", "running", "old-digest"))
        rows = [
            ("s1", 1, "imported", None, "2026-11-29T17:00:00+00:00"),
            ("s2", 2, "failed", "page_interaction_failed", None),
            ("s3", 3, "awaiting_operator", "permission_or_control", None),
            ("s4", 4, "pending", None, None),
        ]
        for slot_id, position, state, failure, intent in rows:
            con.execute("INSERT INTO collection_slots(project_id, run_id, slot_id, position, state, failure, intent_at) "
                        "VALUES (?, ?, ?, ?, ?, ?, ?)",
                        ("case", "run-1", slot_id, position, state, failure, intent))
    return store, actor


def test_renewal_releases_only_slots_without_a_submission_intent(tmp_path):
    store, actor = _seed(tmp_path)
    now = datetime.now(timezone.utc)
    permission = BrowserPermission("case", "geo-research", "renewed-approval",
                                   now - timedelta(minutes=1), now + timedelta(hours=1), 8, 1)
    service = CollectionService(store, permission)
    digest = service.renew_approval(actor, Ref("case", "run", "run-1", 1), permission)
    assert digest

    with store.connection() as con:
        run = con.execute("SELECT approval_digest FROM collection_runs WHERE project_id='case' AND run_id='run-1'").fetchone()
        states = {row["slot_id"]: (row["state"], row["failure"], row["intent_at"]) for row in con.execute(
            "SELECT slot_id, state, failure, intent_at FROM collection_slots "
            "WHERE project_id='case' AND run_id='run-1'")}
    assert run["approval_digest"] == digest
    assert states["s1"][0] == "imported"
    assert states["s1"][2] is not None
    assert states["s2"] == ("retryable", None, None)
    assert states["s3"] == ("retryable", None, None)
    assert states["s4"][0] == "pending"
