from datetime import datetime, timezone

from fastapi.testclient import TestClient

from test_artifacts_reviews import fixture_case
from test_bootstrap import implementation
from test_imports import project


ORIGIN = "http://127.0.0.1:8765"
TOKEN = "local-development-test-token"
PREFIX = "/api/projects/case"


def app_case(project):
    store, actor, _ = project
    _, _, articles, _, _, request, body, _ = fixture_case(project)
    draft = articles.stage_artifact(actor, request, body)
    m = implementation("web.app")
    snapshot_id = articles.diagnoses.read(actor, request.diagnosis)["metric_scope"]["object_id"]
    app = m.create_app(m.WebSettings(store.path.parent, ORIGIN, "case", TOKEN), store)
    return TestClient(app, base_url=ORIGIN), snapshot_id, request.diagnosis.object_id, draft


def authenticate(client):
    login = client.post("/session", json={"token": TOKEN}, headers={"Origin": ORIGIN})
    assert login.status_code == 200
    return {"Origin": ORIGIN, "X-CSRF-Token": login.json()["csrf"]}


def test_workbench_routes_metrics_evidence_artifact_and_export(project):
    client, snapshot, diagnosis, draft = app_case(project)
    authenticate(client)
    assert client.get("/").status_code == 200
    assert client.get(f"{PREFIX}/observations?cohort=exploratory").json() == []
    assert client.get(f"{PREFIX}/metrics/{snapshot}").json()["ref"]["object_id"] == snapshot
    assert client.get(f"{PREFIX}/evidence/{diagnosis}?kind=diagnosis").json()["edges"]
    assert client.get(f"{PREFIX}/artifacts/{draft.ref.object_id}?revision=1").json()["state"] == "pending_review"
    assert client.get(f"{PREFIX}/exports/{snapshot}").json()["raw_evidence_shared"] is False


def test_owner_research_review_does_not_approve_professional_release(project):
    client, _, _, draft = app_case(project)
    headers = authenticate(client)
    path = f"{PREFIX}/artifacts/{draft.ref.object_id}/owner-review?revision=1"
    data = {"decision": "accepted_for_research_demo", "note": "Scope confirmed"}
    first = client.post(path, json=data, headers=headers)
    assert first.status_code == 200
    assert first.json() == {"owner_state": "accepted_for_research_demo", "professional_state": "pending_review"}
    assert client.post(path, json=data, headers=headers).json() == first.json()
    assert client.post(path, json=dict(data, note="Changed"), headers=headers).status_code == 400


def test_workbench_confirms_run_target_from_captured_evidence(project):
    from geo_insight.agent.public_sources import record_public_snapshot
    from geo_insight.analytics.metrics import MetricQuery, MetricService
    from geo_insight.observations.imports import ImportBatch, ImportRecord, ObservationService
    from geo_insight.security.egress import PublicSnapshot
    from test_imports import make_obs, raw
    from test_run_target import _live_run

    store, actor, questions = project
    observation = make_obs("web-run-sample", answer="样本回答把测试机构列为候选。")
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
    app_module = implementation("web.app")
    client = TestClient(app_module.create_app(
        app_module.WebSettings(store.path.parent, ORIGIN, "case", TOKEN), store), base_url=ORIGIN)
    headers = authenticate(client)
    response = client.post(f"{PREFIX}/geo-runs/run-1/target",
                           json={"name": "测试机构", "website": url}, headers=headers)
    assert response.status_code == 200
    assert response.json()["target"]["kind"] == "brand_candidate"


def test_roles_csrf_and_route_project_scope(project):
    client, snapshot, _, draft = app_case(project)
    assert client.get(f"{PREFIX}/metrics/{snapshot}").status_code == 401
    headers = authenticate(client)
    assert client.get(f"/api/projects/other/artifacts/{draft.ref.object_id}/preview?revision=1").status_code == 403
    assert client.post(f"{PREFIX}/research-intents", json={"text": "启动研究", "snapshot": snapshot}).status_code == 403
    bad = {**headers, "Origin": "https://public.example"}
    assert client.post(f"{PREFIX}/research-intents", json={"text": "启动研究", "snapshot": snapshot}, headers=bad).status_code == 403


def test_registered_reviewer_can_sign_in_without_operator_permissions(project):
    store, actor, _ = project
    with store.transaction() as con:
        con.execute("INSERT INTO project_members VALUES (?, ?, ?)", (actor.project_id, "licensed-reviewer", "reviewer"))
    module = implementation("web.app")
    settings = module.WebSettings(store.path.parent, ORIGIN, actor.project_id, TOKEN,
                                  reviewer_id="licensed-reviewer", reviewer_token="separate-review-only-token")
    client = TestClient(module.create_app(settings, store), base_url=ORIGIN)
    login = client.post("/session", json={"token": "separate-review-only-token"}, headers={"Origin": ORIGIN})
    assert login.raise_for_status().json()["role"] == "legal_reviewer"
    headers = {"Origin": ORIGIN, "X-CSRF-Token": login.json()["csrf"]}
    assert client.post(f"{PREFIX}/research-intents", json={"text": "启动研究", "snapshot": "fixture"}, headers=headers).status_code == 403


def test_natural_language_research_start_followup_and_resume_same_scope(project):
    client, snapshot, _, _ = app_case(project)
    guards = authenticate(client)
    current = client.get(f"{PREFIX}/runs").json()
    preview = client.post(f"{PREFIX}/research-intents", headers=guards,
                          json={"text": "启动研究：核验现有观测", "snapshot": snapshot}).json()
    assert preview["kind"] == "start" and client.get(f"{PREFIX}/runs").json() == current
    url = f"{PREFIX}/research-intents/{preview['intent_id']}/confirm"
    result = client.post(url, headers=guards, json={"idempotency_key": "intent-a"}).json()
    assert client.post(url, headers=guards, json={"idempotency_key": "intent-a"}).json() == result
    run_id = result["run_id"]
    assert run_id in {row["run_id"] for row in client.get(f"{PREFIX}/runs").json()}
    exported = client.get(f"{PREFIX}/exports/{snapshot}").raise_for_status().json()
    assert exported["runs"][0]["run_id"] == run_id and exported["runs"][0]["mode"] == "local_case_evidence"
    assert "核验现有观测" not in str(exported)
    resume = client.post(f"{PREFIX}/research-intents", headers=guards,
                         json={"text": "继续研究", "snapshot": snapshot, "run_id": run_id}).json()
    resumed = client.post(f"{PREFIX}/research-intents/{resume['intent_id']}/confirm", headers=guards,
                          json={"idempotency_key": "intent-b"}).json()
    assert resumed["run_id"] == run_id and resumed["policy_version"] == result["policy_version"]
    question = client.post(f"{PREFIX}/research-intents", headers=guards,
                           json={"text": "诊断追问：本地有哪份诊断", "snapshot": snapshot}).json()
    answer = client.post(f"{PREFIX}/research-intents/{question['intent_id']}/confirm", headers=guards,
                         json={"idempotency_key": "intent-c"}).json()
    assert answer["diagnoses"] and "run_id" not in answer


def test_untrusted_markdown_is_escaped_and_preview_is_isolated(project):
    client, _, _, draft = app_case(project)
    authenticate(client)
    rendering = implementation("web.rendering")
    html = rendering.render_markdown("<script>placeholder</script>\n\n![image](https://public.example/picture.png)", isolated=True)
    assert "<script" not in html and "<img" not in html
    preview = client.get(f"{PREFIX}/artifacts/{draft.ref.object_id}/preview?revision=1")
    assert preview.status_code == 200 and "sandbox" in preview.headers["content-security-policy"]
    assert "default-src 'none'" in preview.headers["content-security-policy"]


def test_unavailable_provider_leaves_business_views_available(project, monkeypatch):
    monkeypatch.delenv("DASHSCOPE_API_KEY", raising=False)
    client, snapshot, _, _ = app_case(project)
    authenticate(client)
    assert client.get(f"{PREFIX}/metrics/{snapshot}").status_code == 200
    assert client.get(f"{PREFIX}/exports/{snapshot}").status_code == 200


def test_local_research_worker_uses_the_confirmed_metric_scope(project):
    store, actor, _ = project
    client, snapshot, _, _ = app_case(project)
    guards = authenticate(client)
    preview = client.post(f"{PREFIX}/research-intents", headers=guards,
                          json={"text": "启动研究：核验官网证据", "snapshot": snapshot}).json()
    result = client.post(f"{PREFIX}/research-intents/{preview['intent_id']}/confirm", headers=guards,
                         json={"idempotency_key": "local-graph"}).json()
    module = implementation("worker.case_research")
    recovered = module.process_next_case_run(store, actor, store.path.parent / "local-graph.sqlite3")
    assert recovered["run_id"] == result["run_id"] and recovered["mode"] == "local_case_evidence"
    assert "read_public_capture" in recovered["selected_tools"]
    attached = client.get(f"{PREFIX}/evidence/{snapshot}?kind=metrics&direction=dependents").json()
    diagnostic = next(item for item in attached["refs"] if item["kind"] == "diagnosis")
    supplement = client.post(f"{PREFIX}/research-intents", headers=guards, json={
        "text": "补充证据：补看项目诊断", "snapshot": snapshot, "run_id": result["run_id"],
        "evidence": [{key: diagnostic[key] for key in ("kind", "object_id", "revision")}],
    }).raise_for_status().json()
    client.post(f"{PREFIX}/research-intents/{supplement['intent_id']}/confirm", headers=guards,
                json={"idempotency_key": "local-supplement"}).raise_for_status()
    continued = module.process_next_case_run(store, actor, store.path.parent / "local-graph.sqlite3")
    assert continued["run_id"] == result["run_id"] and continued["plan_version"] == 2
    assert "read_supplement" in continued["selected_tools"]


def test_new_confirmation_remains_queued_if_an_active_worker_finishes(project):
    store, _, _ = project
    client, snapshot, _, _ = app_case(project)
    headers = authenticate(client)
    preview = client.post(f"{PREFIX}/research-intents", headers=headers,
                          json={"text": "启动研究", "snapshot": snapshot}).raise_for_status().json()
    initial = client.post(f"{PREFIX}/research-intents/{preview['intent_id']}/confirm", headers=headers,
                         json={"idempotency_key": "queued-first"}).raise_for_status().json()
    leases = implementation("worker.leases")
    now = datetime.now(timezone.utc)
    active = leases.claim_next(store, "active", now)
    resumed = client.post(f"{PREFIX}/research-intents", headers=headers, json={"text": "继续研究",
                         "snapshot": snapshot, "run_id": initial["run_id"]}).raise_for_status().json()
    client.post(f"{PREFIX}/research-intents/{resumed['intent_id']}/confirm", headers=headers,
                json={"idempotency_key": "queued-later"}).raise_for_status()
    leases.release(store, active, datetime.now(timezone.utc), state="done")
    replacement = leases.claim_next(store, "next", datetime.now(timezone.utc))
    assert replacement.run == active.run and replacement.queued_generation > active.queued_generation
