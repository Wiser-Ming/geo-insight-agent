import asyncio
import json

import pytest

from geo_insight.agent import supervisor
from geo_insight.analytics.extraction import (
    ExtractionCandidate, ExtractionReview, ExtractionService, MentionCandidate,
)
from geo_insight.analytics.metrics import MetricQuery, MetricService
from geo_insight.core.access import Actor, Ref, Role
from geo_insight.delivery.report_revisions import DeliveryRevisionConflict, DeliveryRevisionService
from test_collection_snapshot_version import ControlledFixtureCollector, _first_pass, _run_fixture
from test_delivery_revisions import _confirmed
from test_imports import project  # noqa: F401 - re-exported pytest fixture
from test_web_delivery_flow import PREFIX, _client


def _approve_current_extraction(store, actor, observation_id):
    extraction = ExtractionService(store)
    observation = Ref(actor.project_id, "observation", observation_id, 1)
    current = extraction.current(actor, observation)
    assert current is not None
    reviewer = Actor(actor.project_id, "fixture-reviewer", Role.REVIEWER)
    extraction.review_extraction(reviewer, current.ref, ExtractionReview("approve", "controlled review"))


def _stage_changed_extraction(store, actor, observation_id):
    extraction = ExtractionService(store)
    observation = Ref(actor.project_id, "observation", observation_id, 1)
    draft = extraction.stage_extraction(
        actor, observation,
        ExtractionCandidate((MentionCandidate("测试机构", "firm", "测试机构是候选。", "recommended"),),
                            coverage="partial"),
    )
    extraction.review_extraction(Actor(actor.project_id, "fixture-reviewer", Role.REVIEWER), draft,
                                 ExtractionReview("approve", "controlled review"))


def test_interrupted_pointer_advances_to_the_current_snapshot(tmp_path):
    collector = ControlledFixtureCollector(interrupt_at=2)
    store, actor, service, run, collector = _run_fixture(tmp_path, collector)
    asyncio.run(_first_pass(tmp_path, store, actor, service, run, collector))
    phase = service.status(actor, run)
    assert phase["sampling"]["state"] == "partial" and phase["research"]
    asyncio.run(service.reconcile(actor, run, collector))
    asyncio.run(service.advance(actor, run, collector))
    assert service.status(actor, run)["state"] == "complete"

    # Simulate a crash after writing the new metric_id but before research was stored.
    detail = service.status(actor, run)
    query = MetricQuery(Ref(**detail["plan"]["question_set"]), "exploratory", "unknown",
                        collection_run_id=run.object_id, source_type="fixture")
    interrupted = MetricService(store).compute_metrics(actor, query).ref
    with store.transaction() as con:
        con.execute("UPDATE collection_research SET metric_id=?, result=NULL, delivery=NULL "
                    "WHERE project_id=? AND run_id=?",
                    (interrupted.object_id, actor.project_id, run.object_id))
    # Evidence changes while the pointer is stale.
    _approve_current_extraction(store, actor, detail["slots"][0]["observation_id"])

    asyncio.run(supervisor.continue_browser_research(store, actor, run))
    repaired = service.status(actor, run)
    assert repaired["analysis"]["state"] == "current"
    assert repaired["research"]["snapshot"]["object_id"] != interrupted.object_id
    assert repaired["research"]["snapshot"] == repaired["analysis"]["snapshot"]
    assert repaired["delivery"]["snapshot"] == repaired["research"]["snapshot"]
    receipt = service.verify_collection(actor, run)
    assert receipt["metrics_verified"] and receipt["research_scope_verified"] and receipt["delivery_scope_verified"]
    assert receipt["current_snapshot"] == repaired["research"]["snapshot"]


def test_stale_analysis_recovers_through_web_resume_and_default_download_is_current(project):
    store, actor, run, snapshot, target = _confirmed(project)
    revisions = DeliveryRevisionService(store)
    first = revisions.refresh(actor, run)
    assert first["state"] == "ready_for_review"
    with store.connection() as con:
        observation_id = con.execute("SELECT observation_id FROM collection_slots WHERE project_id=? AND run_id=?",
                                     (actor.project_id, run.object_id)).fetchone()[0]
    _stage_changed_extraction(store, actor, observation_id)

    client, headers = _client(store)
    route = f"{PREFIX}/geo-runs/{run.object_id}"
    stale = client.get(route, headers=headers).json()
    assert stale["analysis"]["state"] == "stale"
    assert client.get(route + "/delivery", headers=headers).status_code == 409
    assert client.get(route + "/delivery?revision=1", headers=headers).status_code == 200
    history = client.get(route + "/delivery/revisions", headers=headers).json()
    assert history["current_revision"] is None and all(not item["current"] for item in history["revisions"])

    resumed = client.post(route + "/actions", headers=headers, json={"action": "resume"})
    assert resumed.status_code == 200
    repaired = client.get(route, headers=headers).json()
    assert repaired["analysis"]["state"] == "current"
    assert repaired["delivery"]["revision"] == first["revision"] + 1
    download = client.get(route + "/delivery", headers=headers)
    assert download.status_code == 200 and download.headers["x-delivery-revision"] == str(repaired["delivery"]["revision"])
    updated = client.get(route + "/delivery/revisions", headers=headers).json()
    assert updated["current_revision"] == repaired["delivery"]["revision"]
    assert updated["revisions"][0]["current"] is True
    assert client.get(route + "/delivery?revision=1", headers=headers).json() == first["report"]


def test_render_publish_race_rejects_a_report_with_changed_evidence(project, monkeypatch):
    from geo_insight.delivery import report_revisions as module

    store, actor, run, snapshot, target = _confirmed(project)
    revisions = module.DeliveryRevisionService(store)
    first = revisions.refresh(actor, run)
    with store.connection() as con:
        observation_id = con.execute("SELECT observation_id FROM collection_slots WHERE project_id=? AND run_id=?",
                                     (actor.project_id, run.object_id)).fetchone()[0]
    generate = module.run_collection_delivery

    def render(*args, **kwargs):
        payload = generate(*args, **kwargs)
        _stage_changed_extraction(store, actor, observation_id)
        return payload

    monkeypatch.setattr(module, "run_collection_delivery", render)
    with pytest.raises(DeliveryRevisionConflict, match="证据版本"):
        revisions.refresh(actor, run)
    assert [row.revision for row in revisions.list(actor, run)] == [first["revision"]]
    assert revisions.read(actor, run).payload == first


def test_new_snapshot_registers_a_bound_plan_before_its_tools(tmp_path):
    collector = ControlledFixtureCollector(interrupt_at=2)
    store, actor, service, run, collector = _run_fixture(tmp_path, collector)
    asyncio.run(_first_pass(tmp_path, store, actor, service, run, collector))
    phase_plan = service.status(actor, run)["research"]["plan_version"]
    asyncio.run(service.reconcile(actor, run, collector))
    asyncio.run(service.advance(actor, run, collector))
    asyncio.run(supervisor.continue_browser_research(store, actor, run))
    detail = service.status(actor, run)
    research = detail["research"]
    assert detail["analysis"]["state"] == "current"

    with store.connection() as con:
        events = con.execute(
            """SELECT seq, kind, data FROM run_events WHERE project_id=? AND run_id=?
               AND kind IN ('plan_created','plan_revised','evidence_checked','collection_research','attempt_reserved')
               ORDER BY seq""", (actor.project_id, run.object_id)).fetchall()
        plans = {row["version"]: json.loads(row["payload"]) for row in con.execute(
            "SELECT version, payload FROM plan_versions WHERE project_id=? AND run_id=?",
            (actor.project_id, run.object_id)).fetchall()}
        scoped = con.execute(
            """SELECT COUNT(*) FROM run_attempts WHERE project_id=? AND run_id=? AND kind='tool'
               AND action_id LIKE ?""",
            (actor.project_id, run.object_id, f"local-evidence-{research['snapshot']['object_id'][:12]}-%")).fetchone()[0]
        total = con.execute("SELECT COUNT(*) FROM run_attempts WHERE project_id=? AND run_id=? AND kind='tool'",
                            (actor.project_id, run.object_id)).fetchone()[0]
    recomputed = [row["seq"] for row in events
                  if row["kind"] == "collection_research" and json.loads(row["data"]).get("state") == "recomputed"]
    after = [row for row in events if not recomputed or row["seq"] > max(recomputed)]
    bound = [version for version, payload in plans.items() if payload.get("scope") == research["snapshot"]["object_id"]]
    assert bound, f"the new snapshot must own a persisted plan; scopes={[p.get('scope') for p in plans.values()]}"
    assert min(bound) > phase_plan
    plan_seq = [row["seq"] for row in after if row["kind"] in {"plan_created", "plan_revised"}
                and json.loads(row["data"])["version"] in bound]
    tool_seq = [row["seq"] for row in after if row["kind"] == "evidence_checked"]
    assert plan_seq and tool_seq and min(plan_seq) < min(tool_seq), \
        "tools must not run before the plan is bound to the input snapshot"
    checked = [json.loads(row["data"])["plan_version"] for row in after if row["kind"] == "evidence_checked"]
    assert checked and min(checked) >= min(bound)
    assert len(research["selected_tools"]) == scoped and scoped < total
