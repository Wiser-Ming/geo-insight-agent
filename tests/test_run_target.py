from dataclasses import asdict
import json

import pytest

from geo_insight.agent.public_sources import record_public_snapshot
from geo_insight.analytics.metrics import MetricQuery, MetricService
from geo_insight.casework.acceptance import CaseService
from geo_insight.casework.diagnosis import Claim, DiagnosisInput, DiagnosisService
from geo_insight.core.access import Ref
from geo_insight.delivery.graph import run_collection_delivery
from geo_insight.observations.imports import ImportBatch, ImportRecord, ObservationService
from geo_insight.security.egress import PublicSnapshot
from test_imports import make_obs, project, raw


def _live_run(store, questions, observation_id: str, captured_at: str) -> None:
    with store.transaction() as con:
        con.execute("INSERT INTO runs(project_id, run_id, snapshot, policy, policy_digest, overrun) "
                    "VALUES (?, ?, ?, ?, ?, 0)",
                    ("case", "run-1", json.dumps(asdict(questions)), "{}", "0" * 64))
        con.execute("INSERT INTO collection_runs(project_id, run_id, plan, mode, state) VALUES (?, ?, ?, ?, ?)",
                    ("case", "run-1", json.dumps({"question_set": asdict(questions)}), "browser_live", "complete"))
        con.execute("INSERT INTO collection_slots(project_id, run_id, slot_id, position, state, intent_at, "
                    "observation_id) VALUES (?, ?, ?, ?, ?, ?, ?)",
                    ("case", "run-1", "slot-1", 1, "imported", captured_at, observation_id))


def test_run_target_needs_captured_site_and_run_samples(project):
    from geo_insight.delivery.collection_report import _find_target

    store, actor, questions = project
    observation = make_obs("run-sample-1", answer="样本回答把测试机构列为候选。")
    observation["source_type"] = "consumer_web"
    imported = ObservationService(store).import_batch(
        actor, ImportBatch("run", questions, "formal", (ImportRecord(raw(observation)),)),
    ).observations[0]
    _live_run(store, questions, imported.object_id, observation["captured_at"])
    metrics = MetricService(store)
    snapshot = metrics.compute_metrics(actor, MetricQuery(
        questions, "formal", "快速", collection_run_id="run-1", source_type="consumer_web",
    )).ref
    case = CaseService(store)
    url = "https://brand.example/service"
    with pytest.raises(ValueError, match="Capture the confirmed website"):
        case.confirm_run_target(actor, "run-1", "测试机构", url)

    site = record_public_snapshot(store, actor, PublicSnapshot(
        url, url,
        ('<title>测试机构服务说明</title><h1>家事服务说明</h1>'
         '<p>提供婚姻家事法律咨询与资料准备说明。</p>'
         '<a href="https://brand.example/contact">咨询入口</a>').encode(),
        "text/html", 200, (),
    ))
    target = case.confirm_run_target(actor, "run-1", "测试机构", url)
    assert target.kind == "brand_candidate" and target.revision == 1
    with pytest.raises(ValueError, match="recommendation sample"):
        case.confirm_run_target(actor, "run-1", "测试机构", url, observation_ids=("elsewhere",))
    with pytest.raises(ValueError, match="captured website reads"):
        case.confirm_run_target(actor, "run-1", "测试机构", url, supporting_urls=("https://brand.example/other",))

    with store.connection() as con:
        row = con.execute("SELECT payload FROM brand_candidates WHERE project_id=? AND candidate_id=?",
                          (actor.project_id, target.object_id)).fetchone()
    payload = json.loads(row["payload"])
    assert payload["metric_scope"] == asdict(snapshot)
    assert payload["observation_ids"] == [imported.object_id]
    assert payload["site_evidence"] == [asdict(site)]
    assert payload["website_scope_state"] == "verified"

    analysis = {"observations": [{"observation_id": imported.object_id, "group": "recommendation",
                                 "entities": [{"name": "测试机构", "anchor_matches_original": True}]}]}
    found = _find_target(store, actor, snapshot, analysis, metrics.read_snapshot(actor, snapshot))
    assert found["name"] == "测试机构"
    assert found["observation_ids"] == [imported.object_id]
    diagnosis = DiagnosisService(store).build_diagnosis(
        actor, DiagnosisInput(snapshot, (Claim("sample-groups", "本次快照包含 1 条推荐型观测。",
                                               "observation", (snapshot,)),), "brand", Ref(**found["ref"])), [],
    )
    assert diagnosis.kind == "diagnosis"

    research = {"run_id": "run-1", "snapshot": asdict(snapshot), "stop_reason": "evidence_sufficient",
                "plan_version": 2, "gaps": [], "selected_tools": ["read_metrics"]}
    with store.transaction() as con:
        con.execute("INSERT INTO collection_research(project_id, run_id, metric_id, result) VALUES (?, ?, ?, ?)",
                    ("case", "run-1", snapshot.object_id, json.dumps(research)))
    result = run_collection_delivery(store, actor, Ref("case", "run", "run-1", 1), research, "browser_live")
    assert result["state"] == "ready_for_review"
    assert {item["kind"] for item in result["artifacts"]} == {"content", "website"}
    assert result["report"]["target"]["name"] == "测试机构"
    own = [row for row in result["publishing_channels"] if row["channel_role"] == "own_channel"]
    assert own and own[0]["state"] == "pending"
    assert all(claim["semantic_state"] == "supported"
               for artifact in result["artifacts"] for claim in artifact["claims"])


def test_cli_confirms_run_target(project, tmp_path, capsys):
    from test_bootstrap import implementation

    store, actor, questions = project
    observation = make_obs("run-sample-2", answer="样本回答把测试机构列为候选。")
    observation["source_type"] = "consumer_web"
    imported = ObservationService(store).import_batch(
        actor, ImportBatch("run", questions, "formal", (ImportRecord(raw(observation)),)),
    ).observations[0]
    _live_run(store, questions, imported.object_id, observation["captured_at"])
    MetricService(store).compute_metrics(actor, MetricQuery(
        questions, "formal", "快速", collection_run_id="run-1", source_type="consumer_web",
    ))
    url = "https://brand.example/service"
    record_public_snapshot(store, actor, PublicSnapshot(url, url, b"<h1>Service page</h1>", "text/html", 200, ()))
    code = implementation("cli").main([
        "case", "confirm-target", "--project", "case", "--data-dir", str(tmp_path / "data"),
        "--run", "run-1", "--name", "测试机构", "--website", url,
    ])
    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["target"]["kind"] == "brand_candidate"
    assert payload["target"]["object_id"]
