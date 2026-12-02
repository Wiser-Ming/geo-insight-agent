from dataclasses import asdict
import json

from geo_insight.collection.scheduler import CollectionService, sampling_summary
from geo_insight.core.access import Ref
from test_imports import project


def _seed(project, slots, *, queue_state="running", planned=None, run_id="run-1"):
    store, actor, questions = project
    planned = planned or [{"slot_id": slot_id, "position": index, "question_id": "Q01", "prompt": "问题",
                           "round_no": 1}
                          for index, slot_id in enumerate((row[0] for row in slots), start=1)]
    plan = {"digest": "plan-digest", "question_set": asdict(questions), "slots": planned}
    with store.transaction() as con:
        con.execute("INSERT INTO runs(project_id, run_id, snapshot, policy, policy_digest, overrun) "
                    "VALUES (?, ?, ?, ?, ?, 0)",
                    (actor.project_id, run_id, json.dumps(asdict(questions)), "{}", "0" * 64))
        con.execute("INSERT INTO collection_runs(project_id, run_id, plan, mode, state) VALUES (?, ?, ?, ?, ?)",
                    (actor.project_id, run_id, json.dumps(plan), "browser_live", queue_state))
        for slot_id, position, state, observation in slots:
            con.execute("INSERT INTO collection_slots(project_id, run_id, slot_id, position, state, observation_id) "
                        "VALUES (?, ?, ?, ?, ?, ?)",
                        (actor.project_id, run_id, slot_id, position, state, observation))
    return store, actor, Ref(actor.project_id, "run", run_id, 1)


def test_new_pending_run_is_waiting_as_not_started(project):
    store, actor, run = _seed(project, [("s1", 1, "pending", None)])
    sampling = CollectionService(store).sampling_status(actor, run)
    assert sampling["state"] == "waiting"
    assert sampling["reason"] == "not_started"
    assert sampling["queue_state"] == "running"
    assert sampling["valid_denominator"] == 0
    assert sampling["planned"] == 1 and sampling["imported"] == 0
    assert sampling["not_started_slots"] == ["s1"]
    assert sampling["integrity_issues"] == []


def test_waiting_reasons_distinguish_reconcile_import_and_operator(project):
    cases = [("awaiting_reconciliation", "awaiting_reconciliation"), ("sent", "awaiting_reconciliation"),
             ("captured", "import_pending"), ("awaiting_operator", "awaiting_operator"),
             ("retryable", "retryable")]
    for index, (slot_state, reason) in enumerate(cases, start=1):
        store, actor, run = _seed(project, [("s1", 1, slot_state, None)], run_id=f"run-{index}")
        sampling = CollectionService(store).sampling_status(actor, run)
        assert sampling["state"] == "waiting", slot_state
        assert sampling["reason"] == reason, slot_state
        assert sampling["waiting_slots"] == ["s1"]


def test_queue_exhausted_stays_partial_after_the_run_is_complete(project):
    store, actor, run = _seed(project, [("s1", 1, "imported", "obs-1"), ("s2", 2, "failed", None)],
                              queue_state="complete")
    sampling = CollectionService(store).sampling_status(actor, run)
    assert sampling["state"] == "partial"
    assert sampling["reason"] == "queue_exhausted"
    assert sampling["failed_slots"] == ["s2"]
    assert sampling["valid_denominator"] == 1


def test_terminal_and_control_states_keep_the_queue_separate(project):
    store, actor, run = _seed(project, [("s1", 1, "failed", None), ("s2", 2, "cancelled", None)],
                              queue_state="complete", run_id="run-1")
    sampling = CollectionService(store).sampling_status(actor, run)
    assert sampling["state"] == "empty" and sampling["reason"] == "failed"
    assert sampling["queue_state"] == "complete"

    store, actor, run = _seed(project, [("s1", 1, "pending", None)], queue_state="paused", run_id="run-2")
    sampling = CollectionService(store).sampling_status(actor, run)
    assert sampling["state"] == "waiting" and sampling["queue_state"] == "paused"

    store, actor, run = _seed(project, [("s1", 1, "cancelled", None)], queue_state="cancelled", run_id="run-3")
    sampling = CollectionService(store).sampling_status(actor, run)
    assert sampling["state"] == "empty" and sampling["reason"] == "cancelled"
    assert sampling["queue_state"] == "cancelled"


def test_one_observation_bound_to_two_slots_is_not_two_samples(project):
    store, actor, run = _seed(project, [("s1", 1, "imported", "obs-1"), ("s2", 2, "imported", "obs-1")],
                              queue_state="complete")
    sampling = CollectionService(store).sampling_status(actor, run)
    assert sampling["valid_denominator"] == 0
    assert sampling["duplicate_observation_bindings"] == ["obs-1"]
    assert "duplicate_observation_binding" in sampling["integrity_issues"]
    assert sampling["state"] == "empty"


def test_missing_binding_and_unknown_rows_are_reported_as_integrity_issues(project):
    store, actor, run = _seed(project, [("s1", 1, "imported", None), ("s2", 2, "pending", None)],
                              queue_state="complete")
    sampling = CollectionService(store).sampling_status(actor, run)
    assert sampling["unbound_slots"] == ["s1"]
    assert "imported_without_binding" in sampling["integrity_issues"]
    receipt = CollectionService(store).verify_collection(actor, run)
    assert receipt["metrics_verified"] is False and receipt["capture_complete"] is False
    assert "imported_without_binding" in receipt["integrity_issues"]


def test_delivery_sampling_detail_uses_the_same_contract(project):
    from geo_insight.delivery.graph import _sampling_detail

    store, actor, run = _seed(project, [("s1", 1, "imported", "obs-1"), ("s2", 2, "imported", "obs-2"),
                                        ("s3", 3, "failed", None)], queue_state="complete")
    service = CollectionService(store).sampling_status(actor, run)
    detail = _sampling_detail(store, run)
    for key in ("planned", "imported", "failed", "pending", "state", "reason", "queue_state",
                "valid_denominator", "integrity_issues"):
        assert detail[key] == service[key], key
    assert detail["state"] == "partial"


def test_legacy_pending_state_keeps_its_meaning(project):
    plan = {"slots": [{"slot_id": f"s{index}"} for index in range(1, 4)]}
    slots = [{"slot_id": "s1", "state": "imported", "observation_id": "obs-1"},
             {"slot_id": "s2", "state": "imported", "observation_id": "obs-2"},
             {"slot_id": "s3", "state": "pending"}]
    summary = sampling_summary(plan, slots, "running")
    assert summary["pending"] == 1 and summary["imported"] == 2 and summary["state"] == "partial"
