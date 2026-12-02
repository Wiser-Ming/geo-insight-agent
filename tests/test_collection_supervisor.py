import asyncio
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from pathlib import Path
import json

import pytest

from geo_insight.agent.budgets import BudgetPolicy
from geo_insight.core.store import open_store
from test_bootstrap import implementation
from test_imports import project


def test_seed_runs_real_local_browser_and_continues_to_isolated_metrics(tmp_path):
    supervisor = implementation("agent.supervisor")
    planning = implementation("collection.planning")
    store = open_store(tmp_path / "business.sqlite3")
    actor = store.init_project("case")
    seed = "杭州办公室空气净化器怎么选"
    fixture = Path(__file__).parent / "fixtures" / "browser-collection.html"
    now = datetime.now(timezone.utc)
    args = dict(seed=seed, profile=planning.SamplingProfile(question_count=2, repetitions=2),
                start=now, end=now + timedelta(minutes=5), budget=BudgetPolicy(cost_limit_micros=0))
    with pytest.raises(PermissionError, match="platform approval"):
        asyncio.run(supervisor.run_browser_research(store, actor, mode="browser_live", **args))
    result = asyncio.run(supervisor.run_browser_research(store, actor, mode="fixture", fixture=fixture, **args))
    assert result["mode"] == "fixture"
    assert result["stage"] == "metrics_ready"
    assert result["completed"] == result["planned"] == 4
    assert len(result["metric_snapshot"]["denominator_members"] + result["metric_snapshot"]["knowledge_members"]) == 4
    assert result["metric_snapshot"]["scope"]["source_type"] == "fixture"
    assert result["metric_snapshot"]["scope"]["collection_run_id"] == result["run_id"]
    assert result["plan"]["slots"][0]["prompt"] == seed
    assert result["research"]["snapshot"]["object_id"] == result["metric_snapshot"]["ref"]["object_id"]
    assert result["research"]["selected_tools"] == ["read_metrics", "read_public_capture", "check_documented_gaps"]
    assert result["research"]["plan_version"] > 1
    assert result["research"]["gaps"]


def test_cli_opens_fixture_only_when_explicitly_requested(tmp_path, capsys):
    cli = implementation("cli")
    store = open_store(tmp_path / "business.sqlite3")
    store.init_project("case")
    fixture = Path(__file__).parent / "fixtures" / "browser-collection.html"
    base = ["collect", "start", "--project", "case", "--data-dir", str(tmp_path), "--seed", "Local test?",
            "--questions", "1", "--rounds", "1"]
    with pytest.raises(SystemExit):
        cli.main(base)
    capsys.readouterr()
    assert cli.main([*base, "--fixture-page", str(fixture)]) == 0
    captured = json.loads(capsys.readouterr().out)
    assert captured["mode"] == "fixture"
    assert captured["completed"] == 1


def test_cli_reruns_delivery_for_a_completed_run(tmp_path, capsys):
    cli = implementation("cli")
    store = open_store(tmp_path / "business.sqlite3")
    store.init_project("case")
    fixture = Path(__file__).parent / "fixtures" / "browser-collection.html"
    start = ["collect", "start", "--project", "case", "--data-dir", str(tmp_path), "--seed", "Local test?",
             "--questions", "1", "--rounds", "1", "--fixture-page", str(fixture)]
    assert cli.main(start) == 0
    run_id = json.loads(capsys.readouterr().out)["run_id"]
    command = ["collect", "deliver", "--project", "case", "--data-dir", str(tmp_path), "--run", run_id]
    assert cli.main(command) == 0
    delivered = json.loads(capsys.readouterr().out)
    assert delivered["state"] == "partial"
    assert delivered["blocked"] == ["target_confirmation", "channel_permissions", "reviewed_article_facts"]
    assert delivered["snapshot"] == delivered["report"]["snapshot"]
    assert cli.main(command) == 0
    assert json.loads(capsys.readouterr().out) == delivered


def test_cli_exports_a_hashed_bundle_for_a_delivered_run(tmp_path, capsys):
    cli = implementation("cli")
    store = open_store(tmp_path / "business.sqlite3")
    store.init_project("case")
    fixture = Path(__file__).parent / "fixtures" / "browser-collection.html"
    start = ["collect", "start", "--project", "case", "--data-dir", str(tmp_path), "--seed", "Local test?",
             "--questions", "1", "--rounds", "1", "--fixture-page", str(fixture)]
    assert cli.main(start) == 0
    run_id = json.loads(capsys.readouterr().out)["run_id"]
    output = tmp_path / "bundle"
    command = ["collect", "export", "--project", "case", "--data-dir", str(tmp_path), "--run", run_id,
               "--output", str(output)]
    assert cli.main(command) == 0
    payload = json.loads(capsys.readouterr().out)
    assert set(payload["files"]) == {"delivery-report.json", "analysis.json", "channels.json",
                                      "status.json", "lineage.json"}
    status = json.loads((output / "status.json").read_text(encoding="utf-8"))
    assert status["status"]["drafts"] in {"complete", "partial", "missing"}
    assert status["status"]["professional_review"] in {"pending_review", "not_ready"}
    assert "channel_evidence" in status
    manifest = json.loads((output / "sha256-manifest.json").read_text(encoding="utf-8"))
    assert manifest == payload["files"]
    for name, digest in manifest.items():
        assert sha256((output / name).read_bytes()).hexdigest() == digest
    serialized = (output / "delivery-report.json").read_text(encoding="utf-8")
    assert "doubao.com/chat/" not in serialized
    with pytest.raises(SystemExit):
        cli.main(command)


def test_export_bundle_carries_artifacts_and_refuses_private_urls(tmp_path, project):
    commands = implementation("collection.commands")
    store, actor, _ = project
    report = {"schema_version": 1, "analysis": {"sample_groups": {}}, "publishing_channels": [],
              "release_state": "pending_professional_review"}
    detail = {"delivery": {"state": "ready_for_review", "report": report, "artifacts": [
        {"kind": "content", "proposed": {"title": "标题", "body": "正文（来源 1）"}},
        {"kind": "website", "proposed": {"title": "页面"}, "prototype": {"html": "<!doctype html><p>原型</p>"}},
    ]}}
    bundle = commands.export_run_bundle(store, actor, detail, tmp_path / "bundle", "run-1")
    assert set(bundle["files"]) == {"delivery-report.json", "analysis.json", "channels.json",
                                    "status.json", "lineage.json", "article.md", "website-preview.html"}
    article = (tmp_path / "bundle" / "article.md").read_text(encoding="utf-8")
    assert article.startswith("# 标题") and "待专业审核" in article and "正文（来源 1）" in article
    private = {"delivery": {"state": "research_only", "artifacts": [],
                            "report": {"analysis": {}, "publishing_channels": [],
                                       "session": "https://www.doubao.com/chat/secret"}}}
    with pytest.raises(ValueError, match="private conversation"):
        commands.export_run_bundle(store, actor, private, tmp_path / "private", "run-2")


def test_workbench_starts_scoped_collection_and_replays_idempotent_request(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    from test_web_case import ORIGIN, TOKEN, authenticate

    monkeypatch.setenv("GEO_COLLECTION_FIXTURE_PAGE", str(Path(__file__).parent / "fixtures" / "browser-collection.html"))
    app = implementation("web.app")
    store = open_store(tmp_path / "business.sqlite3")
    store.init_project("case")
    client = TestClient(app.create_app(app.WebSettings(tmp_path, ORIGIN, "case", TOKEN), store), base_url=ORIGIN)
    headers = authenticate(client)
    path = "/api/projects/case/geo-runs"
    request = {"seed": "Local case", "question_count": 1, "rounds": 1, "idempotency_key": "collection-web-test"}
    assert client.post(path, json=dict(request, mode="browser_live"), headers=headers).status_code == 403
    request["mode"] = "fixture"
    response = client.post(path, json=request, headers=headers)
    assert response.status_code == 202
    run_id = response.json()["run_id"]
    assert client.post(path, json=request, headers=headers).json()["run_id"] == run_id
    assert client.post(path, json=dict(request, seed="different"), headers=headers).status_code == 400
    with store.connection() as con:
        assert con.execute("SELECT COUNT(*) FROM question_sets WHERE project_id='case'").fetchone()[0] == 1
    status = client.get(path + "/" + run_id).json()
    assert status["state"] == "complete"
    assert [slot["state"] for slot in status["slots"]] == ["imported"]
    assert len(status["snapshot_ids"]) == 1
    analysis = client.get(f"/api/projects/case/analysis/{status['snapshot_ids'][0]}")
    assert analysis.raise_for_status().json()["record_count"] == 1
    assert analysis.json()["observations"][0]["extraction_state"] == "pending_review"
    assert status["research"]["run_id"] == run_id
    assert status["delivery"]["state"] == "partial"
    assert status["delivery"]["report"]["provenance"] == "fixture"
    assert status["delivery"]["report"]["release_state"] == "research_only"
    assert status["delivery"]["report"]["analysis"]["sample_groups"]["recommendation"]["sample_count"] == 1
    assert status["delivery"]["report"]["diagnosis"]["ref"] == status["delivery"]["diagnosis"]
    assert status["delivery"]["artifacts"] == []
    strategy = status["delivery"]["strategies"][0]
    assert strategy["gate"] == "pending_evaluation"
    assert strategy["priority"] == "P0" and strategy["fee_state"] == "unknown"
    assert strategy["diagnosis_basis"] and strategy["evidence"]
    trace = client.get(f"/api/projects/case/evidence/{strategy['ref']['object_id']}?kind=strategy").json()
    assert {"diagnosis", "metrics", "observation", "raw_evidence"} <= {item["kind"] for item in trace["refs"]}
    assert client.get(f"/api/projects/case/runs/{run_id}/event-page").json()["state"] == "done"
    exported = client.get(f"/api/projects/case/geo-runs/{run_id}/delivery")
    assert exported.raise_for_status().json() == status["delivery"]["report"]
    assert "attachment" in exported.headers["content-disposition"]
    assert client.get(f"/api/projects/other/geo-runs/{run_id}/delivery").status_code == 403


def test_live_collection_uses_the_vendored_skill_session(tmp_path, monkeypatch):
    supervisor = implementation("agent.supervisor")
    planning = implementation("collection.planning")
    capability = implementation("collection.capability")
    adapter_module = implementation("collection.skill_adapter")
    page_module = implementation("collection.doubao_page")
    store = open_store(tmp_path / "business.sqlite3")
    actor = store.init_project("case")
    now = datetime.now(timezone.utc)
    permission = capability.BrowserPermission(
        "case", "geo-research", "documented-approval", now - timedelta(minutes=1), now + timedelta(minutes=10),
        max_slots=4, min_interval_seconds=1,
    )
    used = {}

    class Collector:
        source_type = "consumer_web"

        async def collect(self, slot, ticket, before_submit, after_submit):
            session = f"https://www.doubao.com/chat/local_{slot.position}"
            before_submit(None)
            after_submit(session)
            return page_module.BrowserResponse(
                "complete", session, "测试回答", (), (), "unknown", "unknown", "unknown", "inherit",
                datetime.now(timezone.utc), None, "unknown",
            )

    class Session:
        def __init__(self, store, profile, **options):
            used["profile"] = profile
            used["options"] = options

        async def __aenter__(self):
            return Collector()

        async def __aexit__(self, *exc):
            return False

    monkeypatch.setattr(adapter_module, "SkillBrowserSession", Session)
    result = asyncio.run(supervisor.run_browser_research(
        store, actor, seed="成都离婚律师推荐",
        profile=planning.SamplingProfile(question_count=1, repetitions=1),
        start=now, end=now + timedelta(minutes=5), budget=BudgetPolicy(cost_limit_micros=0, run_seconds=600),
        mode="browser_live", permission=permission,
    ))
    assert used["profile"].question_count == 1
    assert "profile_dir" in used["options"]
    assert result["completed"] == 1
    assert result["metric_snapshot"]["scope"]["source_type"] == "consumer_web"


def test_live_mode_ignores_a_configured_fixture_page(tmp_path, monkeypatch):
    from types import SimpleNamespace

    supervisor = implementation("agent.supervisor")
    planning = implementation("collection.planning")
    capability = implementation("collection.capability")
    adapter_module = implementation("collection.skill_adapter")
    supervisor_module = implementation("agent.supervisor")
    store = open_store(tmp_path / "business.sqlite3")
    actor = store.init_project("case")
    now = datetime.now(timezone.utc)
    permission = capability.BrowserPermission(
        "case", "geo-research", "documented-approval", now - timedelta(minutes=1), now + timedelta(minutes=10),
        max_slots=4, min_interval_seconds=1, account_identity_sha256=sha256(b"visible").hexdigest(),
    )
    used = {}

    class Collector:
        source_type = "consumer_web"

        async def collect(self, slot, ticket, before_submit, after_submit):
            session = "https://www.doubao.com/chat/live_1"
            before_submit(None)
            after_submit(session)
            from geo_insight.collection.doubao_page import BrowserResponse
            return BrowserResponse("complete", session, "测试回答", (), (), "unknown", "unknown", "unknown",
                                   "inherit", datetime.now(timezone.utc), None, "unknown")

    class Session:
        def __init__(self, store, profile, **options):
            used.update(options)
            used["profile"] = profile

        async def __aenter__(self):
            return Collector()

        async def __aexit__(self, *exc):
            return False

    class GuardedManager:
        def __init__(self, *args, **kwargs):
            self.args = args

        def account_profile(self, alias):
            return tmp_path / "profile"

        def open(self, *args, **kwargs):
            raise AssertionError("a live run must not open the controlled fixture page")

    monkeypatch.setattr(adapter_module, "SkillBrowserSession", Session)
    monkeypatch.setattr(supervisor_module, "BrowserManager", GuardedManager)
    result = asyncio.run(supervisor.run_browser_research(
        store, actor, seed="成都离婚律师推荐",
        profile=planning.SamplingProfile(question_count=1, repetitions=1),
        start=now, end=now + timedelta(minutes=5), budget=BudgetPolicy(cost_limit_micros=0, run_seconds=600),
        mode="browser_live", permission=permission, fixture=Path(__file__).parent / "fixtures" / "browser-collection.html",
        selectors=SimpleNamespace(account_identity="#account"),
    ))
    assert result["completed"] == 1
    assert used["account_selector"] == "#account"
    assert used["require_identity"] is True
    assert used["expected_identity_sha256"] == permission.account_identity_sha256
