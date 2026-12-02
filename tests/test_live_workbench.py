from fastapi.testclient import TestClient

from geo_insight.core.store import open_store
from geo_insight.web.app import create_app
from geo_insight.web.deps import WebSettings


ORIGIN = "http://127.0.0.1:8765"


def test_local_workbench_bootstraps_operator_without_a_token(tmp_path):
    store = open_store(tmp_path / "business.sqlite3")
    store.init_project("sandbox")
    with TestClient(create_app(WebSettings(tmp_path, ORIGIN, "sandbox"), store),
                    base_url=ORIGIN, client=("127.0.0.1", 50000)) as client:
        assert client.get("/session").status_code == 401
        assert client.post("/session/local", headers={"Origin": "https://foreign.example"}).status_code == 403
        assert client.post("/session/local", headers={"Origin": ORIGIN}, json={}).status_code == 200
        assert client.get("/session").json()["project"] == "sandbox"
        assert client.get("/api/projects/outside/metrics").status_code == 403
        assert client.post("/api/projects/sandbox/geo-runs", json={}, headers={"Origin": ORIGIN}).status_code == 403
        assert 'id="login-form"' not in client.get("/").text


def test_live_model_freezes_questions_on_the_same_run_and_reuses_intent(tmp_path):
    from datetime import datetime, timedelta, timezone

    from geo_insight.agent.budgets import BudgetPolicy
    from geo_insight.agent.live import LiveModel, plan_live_run
    from geo_insight.agent.models import ModelReply, ScriptedProvider
    from geo_insight.collection.capability import BrowserPermission
    from geo_insight.collection.planning import SamplingProfile
    from geo_insight.collection.scheduler import CollectionService

    store = open_store(tmp_path / "business.sqlite3")
    actor = store.init_project("sandbox")
    now = datetime.now(timezone.utc)
    permission = BrowserPermission("sandbox", "test-profile", "test-approval", now - timedelta(minutes=1),
                                   now + timedelta(minutes=30), 10, 1)
    collection = CollectionService(store, permission)
    provider = ScriptedProvider([ModelReply("deepseek-flash", {
        "region": "成都", "industry": "法律服务", "service": "离婚诉讼", "need": "选择团队",
        "intent": "recommendation", "target_brand": None,
        "questions": [
            {"prompt": "成都有哪些处理离婚案件的律师团队？", "group": "recommendation", "intent": "团队选择"},
            {"prompt": "在成都委托离婚律师前应准备哪些资料？", "group": "knowledge", "intent": "委托准备"}
        ]
    }, (), 240, 130)])
    config = LiveModel("sandbox", "deepseek-flash", 100000, provider)
    request = dict(seed="成都离婚律师推荐", profile=SamplingProfile(question_count=2, repetitions=2),
                   budget=BudgetPolicy(cost_limit_micros=100000), request_key="local-run-abc", request_digest="a" * 64)
    run = plan_live_run(collection, actor, config, now, **request)
    assert plan_live_run(collection, actor, config, now, **request) == run
    detail = collection.status(actor, run)
    assert detail["plan"]["slots"][0]["prompt"] == request["seed"]
    assert detail["plan"]["slots"][1]["prompt"] == "在成都委托离婚律师前应准备哪些资料？"
    assert config.session(store, actor, run).intent["service"] == "离婚诉讼"
    assert len(provider.timeouts) == 1
    assert any(event.kind == "model_call" for event in collection.runs.event_page(actor, run, 0, 100))


def test_workbench_accepts_agent_run_without_a_platform_submission_cap(tmp_path, monkeypatch):
    from datetime import datetime, timedelta, timezone
    from hashlib import sha256
    from types import SimpleNamespace

    from geo_insight.agent.live import LiveModel
    from geo_insight.agent.models import ModelReply, ScriptedProvider
    from geo_insight.collection.capability import BrowserPermission
    from geo_insight.web import geo_runs

    store = open_store(tmp_path / "business.sqlite3")
    store.init_project("sandbox")
    now = datetime.now(timezone.utc)
    permission = BrowserPermission(
        "sandbox", "test-profile", "no-cap", now - timedelta(minutes=1), now + timedelta(minutes=30),
        None, 1, account_identity_sha256=sha256(b"account").hexdigest(),
    )
    provider = ScriptedProvider([ModelReply("deepseek-flash", {
        "region": "成都", "industry": "法律服务", "service": "离婚诉讼", "need": "选择团队",
        "intent": "recommendation", "target_brand": None,
        "questions": [{"prompt": "成都离婚律师推荐", "group": "recommendation", "intent": "团队选择"}],
    }, (), 240, 130)])

    async def do_not_launch_browser(*args, **kwargs):
        return {}

    monkeypatch.setattr(geo_runs, "read_browser_settings",
                        lambda _path: (permission, SimpleNamespace(account_identity="#account")))
    monkeypatch.setattr(LiveModel, "configured", lambda: LiveModel("sandbox", "deepseek-flash", 100000, provider))
    monkeypatch.setattr(geo_runs, "continue_browser_research", do_not_launch_browser)
    prefix = "/api/projects/sandbox"
    with TestClient(create_app(WebSettings(tmp_path, ORIGIN, "sandbox"), store),
                    base_url=ORIGIN, client=("127.0.0.1", 50000)) as client:
        session = client.post("/session/local", headers={"Origin": ORIGIN}).json()
        status = client.get(prefix + "/collection/browser/status").json()
        assert status["live"] == "platform_permission_recorded" and status["submissions_left"] is None
        assert status["model_budget_limit_micros"] == 100_000
        response = client.post(prefix + "/geo-runs", headers={"Origin": ORIGIN, "X-CSRF-Token": session["csrf"]},
                               json={"seed": "成都离婚律师推荐", "workflow": "agent", "question_count": 1,
                                     "rounds": 2, "idempotency_key": "no-cap-test"})
        assert response.status_code == 202
        assert len(response.json()["slots"]) == 2
        usage = response.json()["usage"]
        assert usage["budget_limit_micros"] == 100_000
        assert usage["input_tokens"] == 240 and usage["output_tokens"] == 130
        assert usage["estimated_spent_micros"] == 0  # The scripted provider reports tokens without charging.
        assert client.get(prefix + "/geo-runs/" + response.json()["run_id"]).json()["usage"] == usage
