from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict
from threading import Event
from zipfile import ZipFile
from io import BytesIO
from hashlib import sha256
import json

import pytest

from geo_insight.casework.acceptance import CaseService
from geo_insight.core.access import Actor, Ref, Role
from geo_insight.core.store import open_store
from geo_insight.delivery.channel_registry import ChannelRegistry
from geo_insight.delivery.channels import ChannelAssessmentInput
from test_imports import project
from test_web_delivery_flow import NAME, URL, _client, _seed
from test_web_case import PREFIX


RUN = "run-1"
ROUTE = f"{PREFIX}/geo-runs/{RUN}"


def _confirmed(project):
    store, actor, _ = project
    _, snapshot = _seed(project, delivery=False)
    target = CaseService(store).confirm_run_target(actor, RUN, NAME, URL)
    return store, actor, Ref(actor.project_id, "run", RUN, 1), snapshot, target


def _register(store, actor, target, snapshot):
    return ChannelRegistry(store).record_for_target(
        actor, ChannelAssessmentInput("official-website", URL, False, {}, None, ("人工核对栏目",)),
        target=target, snapshot=snapshot, channel_kind="own_channel",
    )


def test_delivery_revisions_are_append_only_and_idempotent(project):
    store, actor, _, snapshot, target = _confirmed(project)
    client, headers = _client(store)
    first = client.post(ROUTE + "/delivery/refresh", headers=headers, json={})
    assert first.status_code == 200, first.text
    assert first.json()["revision"] == 1
    channel = _register(store, actor, target, snapshot)
    second = client.post(ROUTE + "/delivery/refresh", headers=headers, json={})
    assert second.status_code == 200 and second.json()["revision"] == 2
    assert second.json()["publishing_channels"][0]["channel_ref"] == asdict(channel)
    repeated = client.post(ROUTE + "/delivery/refresh", headers=headers, json={})
    assert repeated.json() == second.json()
    history = client.get(ROUTE + "/delivery/revisions", headers=headers)
    assert [entry["revision"] for entry in history.json()["revisions"]] == [2, 1]
    old_report = client.get(ROUTE + "/delivery?revision=1", headers=headers).json()
    assert old_report == first.json()["report"]
    assert client.get(ROUTE + "/delivery", headers=headers).json() == second.json()["report"]


def test_metric_claim_only_trusts_a_calculated_snapshot_rate(project):
    from geo_insight.agent.budgets import BudgetPolicy
    from geo_insight.analytics.extraction import (
        ExtractionCandidate, ExtractionReview, ExtractionService, MentionCandidate,
    )
    from geo_insight.analytics.metrics import MetricQuery, MetricService
    from geo_insight.delivery.graph import _metric_claims
    from geo_insight.observations.imports import ImportBatch, ImportRecord, ObservationService
    from test_imports import make_obs, raw

    store, actor, questions = project
    observation = make_obs("rate-sample", answer=f"{NAME}是候选。")
    observation["source_type"] = "consumer_web"
    imported = ObservationService(store).import_batch(
        actor, ImportBatch("rate", questions, "formal", (ImportRecord(raw(observation)),)),
    ).observations[0]
    with store.transaction() as con:
        con.execute("INSERT INTO runs(project_id, run_id, snapshot, policy, policy_digest, overrun) "
                    "VALUES (?, ?, ?, ?, ?, 0)",
                    (actor.project_id, "rate-run", json.dumps(asdict(questions)), "{}", "0" * 64))
        con.execute("INSERT INTO collection_runs(project_id, run_id, plan, mode, state) VALUES (?, ?, ?, ?, ?)",
                    (actor.project_id, "rate-run", json.dumps({"question_set": asdict(questions)}),
                     "browser_live", "complete"))
        con.execute("INSERT INTO collection_slots(project_id, run_id, slot_id, position, state, intent_at, "
                    "observation_id) VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (actor.project_id, "rate-run", "rate-slot-1", 1, "imported",
                     observation["captured_at"], imported.object_id))
    extraction = ExtractionService(store)
    draft = extraction.stage_extraction(
        actor, imported, ExtractionCandidate((MentionCandidate(NAME, "firm", f"{NAME}是候选。", "recommended"),)),
    )
    query = MetricQuery(questions, "formal", "快速", collection_run_id="rate-run", source_type="consumer_web")
    pending = MetricService(store).compute_metrics(actor, query).ref
    claim = _metric_claims(store, actor, pending, {"name": NAME}, {})[0]
    assert claim["fact_state"] == "unknown" and claim["value"] is None
    assert claim["reason"] == "rate_not_calculated"
    assert claim["unknown_members"] == (imported.object_id,)

    reviewer = Actor(actor.project_id, "fixture-reviewer", Role.REVIEWER)
    extraction.review_extraction(reviewer, draft, ExtractionReview("approve", "fixture review"))
    calculated = MetricService(store).compute_metrics(actor, query).ref
    claim = _metric_claims(store, actor, calculated, {"name": NAME}, {})[0]
    assert claim["fact_state"] == "supported" and claim["value"] == 1.0
    assert (claim["numerator_members"], claim["denominator_members"]) == ((imported.object_id,), (imported.object_id,))

    forged = {"brand_analysis": {"x": {"entity_key": __import__(
        "geo_insight.analytics.entities", fromlist=["firm_key"]).firm_key(NAME), "name": NAME,
        "recommendation": {
        "state": "calculated", "numerator_members": [], "denominator_members": [imported.object_id],
        "unknown_members": [], "value": 0.0}}}}
    claim = _metric_claims(store, actor, calculated, {"name": NAME}, forged)[0]
    assert claim["fact_state"] == "unknown" and claim["value"] is None
    assert claim["reason"] == "view_mismatch"


def test_controlled_assessor_and_sampling_share_the_delivery_report(project):
    from geo_insight.collection.scheduler import CollectionService
    from geo_insight.delivery.graph import run_collection_delivery
    from geo_insight.knowledge.claims import SemanticCheck

    store, actor, run, snapshot, target = _confirmed(project)
    detail = CollectionService(store).status(actor, run)
    result = run_collection_delivery(store, actor, run, detail["research"], "browser_live",
                                     assessor=lambda claim: SemanticCheck("supported", "受控核验", "controlled"))
    report = result["report"]
    assert report["claim_status"] and all(row["fact_state"] == "supported" for row in report["claim_status"])
    assert report["metric_claims"] and report["metric_claims"][0]["value"] is not None
    assert report["status"]["sampling_detail"]["planned"] == 1
    assert report["status"]["sampling_detail"]["imported"] == 1
    assert detail["sampling"]["state"] == "complete"


def test_failed_revision_transaction_keeps_previous_report(project, monkeypatch):
    from geo_insight.delivery.report_revisions import DeliveryRevisionService
    store, actor, run, snapshot, target = _confirmed(project)
    revisions = DeliveryRevisionService(store)
    first = revisions.refresh(actor, run)
    _register(store, actor, target, snapshot)

    def interrupted(*args, **kwargs):
        raise RuntimeError("simulated pointer write failure")

    monkeypatch.setattr(DeliveryRevisionService, "_update_current", interrupted)
    with pytest.raises(RuntimeError, match="simulated pointer write failure"):
        revisions.refresh(actor, run)
    assert revisions.read(actor, run).payload == first
    assert [row.revision for row in revisions.list(actor, run)] == [1]


def test_concurrent_refresh_cannot_publish_stale_evidence(project, monkeypatch):
    from geo_insight.delivery import report_revisions as module
    store, actor, run, snapshot, target = _confirmed(project)
    revisions = module.DeliveryRevisionService(store)
    first = revisions.refresh(actor, run)
    reached = Event()
    release = Event()
    generate = module.run_collection_delivery

    def render(*args, **kwargs):
        payload = generate(*args, **kwargs)
        if not payload["publishing_channels"][0].get("channel_ref") and not reached.is_set():
            reached.set()
            assert release.wait(45)
        return payload

    monkeypatch.setattr(module, "run_collection_delivery", render)
    with ThreadPoolExecutor(max_workers=2) as pool:
        stale = pool.submit(revisions.refresh, actor, run)
        try:
            assert reached.wait(45)
            channel = _register(store, actor, target, snapshot)
            second = revisions.refresh(actor, run)
        finally:
            release.set()
        assert stale.result(timeout=45) == second
    assert second["revision"] == 2
    assert second["publishing_channels"][0]["channel_ref"] == asdict(channel)
    assert revisions.read(actor, run, 1).payload == first
    assert [row.revision for row in revisions.list(actor, run)] == [2, 1]


def test_refresh_retries_after_owner_review_of_the_generated_artifact(project, monkeypatch):
    from geo_insight.delivery import report_revisions as module
    from geo_insight.knowledge.claims import ClaimService

    store, actor, run, _, _ = _confirmed(project)
    generate = module.run_collection_delivery
    reviewed = None

    def render(*args, **kwargs):
        nonlocal reviewed
        payload = generate(*args, **kwargs)
        if reviewed is None:
            reviewed = Ref(**payload["artifacts"][0]["ref"])
            ClaimService(store).record_owner_review(actor, reviewed, "accepted_for_research_demo", "研究演示复核")
        return payload

    monkeypatch.setattr(module, "run_collection_delivery", render)
    result = module.DeliveryRevisionService(store).refresh(actor, run)
    claims = next(artifact["claims"] for artifact in result["artifacts"] if Ref(**artifact["ref"]) == reviewed)
    assert claims and {claim["owner_state"] for claim in claims} == {"accepted_for_research_demo"}
    assert result["revision"] == 1 and result["status"]["professional_review"] == "pending_review"


def test_migration_keeps_one_actual_legacy_report(project):
    store, actor, _ = project
    _seed(project)
    with store.transaction() as con:
        original = con.execute("SELECT delivery FROM collection_research WHERE run_id=?", (RUN,)).fetchone()[0]
        con.execute("DROP TABLE IF EXISTS collection_delivery_revisions")
        con.execute("PRAGMA user_version=26")
    migrated = open_store(store.path)
    open_store(store.path)
    with migrated.connection() as con:
        assert con.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        revisions = con.execute(
            "SELECT revision, payload, created_at FROM collection_delivery_revisions WHERE project_id=? AND run_id=?",
            (actor.project_id, RUN),
        ).fetchall()
    assert len(revisions) == 1 and revisions[0]["revision"] == 1
    assert revisions[0]["created_at"] is None
    assert json.loads(revisions[0]["payload"])["report"] == json.loads(original)["report"]


def test_workbench_download_and_export_preserve_selected_revision(project, tmp_path, capsys):
    from geo_insight.cli import main
    store, actor, _, snapshot, target = _confirmed(project)
    client, headers = _client(store)
    v1 = client.post(ROUTE + "/delivery/refresh", headers=headers, json={})
    assert v1.status_code == 200

    def bundle(version):
        response = client.get(ROUTE + f"/delivery/export?revision={version}", headers=headers)
        assert response.status_code == 200, response.text
        with ZipFile(BytesIO(response.content)) as archive:
            files = {name: archive.read(name) for name in archive.namelist()}
        manifest = json.loads(files.pop("sha256-manifest.json"))
        assert manifest == {name: sha256(content).hexdigest() for name, content in files.items()}
        return files

    first = bundle(1)
    channel = _register(store, actor, target, snapshot)
    second = client.post(ROUTE + "/delivery/refresh", headers=headers, json={})
    assert second.status_code == 200 and second.json()["revision"] == 2
    assert bundle(1) == first
    next_files = bundle(2)
    assert json.loads(first["channels.json"])[0]["channel_ref"] is None
    assert json.loads(next_files["channels.json"])[0]["channel_ref"] == asdict(channel)
    assert json.loads(first["delivery-report.json"]) == v1.json()["report"]
    assert json.loads(next_files["delivery-report.json"]) == second.json()["report"]
    assert client.get(ROUTE + "/delivery/export?revision=999", headers=headers).status_code == 404
    output = tmp_path / "cli-old"
    assert main(["collect", "export", "--project", "case", "--run", RUN, "--revision", "1",
                 "--data-dir", str(store.path.parent), "--output", str(output)]) == 0
    assert json.loads(capsys.readouterr().out)["revision"] == 1
    assert {name: (output / name).read_bytes() for name in first} == first
