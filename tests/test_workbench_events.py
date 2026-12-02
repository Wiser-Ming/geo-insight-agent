from geo_insight.agent.events import append_event
from geo_insight.core.access import Ref
from test_imports import project
from test_web_case import PREFIX, app_case, authenticate


def tracked_run(project):
    store, actor, _ = project
    client, snapshot, _, _ = app_case(project)
    headers = authenticate(client)
    preview = client.post(f"{PREFIX}/research-intents", headers=headers,
                          json={"text": "启动研究", "snapshot": snapshot}).json()
    result = client.post(f"{PREFIX}/research-intents/{preview['intent_id']}/confirm", headers=headers,
                         json={"idempotency_key": "sse-test"}).json()
    return client, store, Ref(actor.project_id, "run", result["run_id"], 1)


def test_sse_reconnect_is_scoped_and_lossless(project):
    client, store, ref = tracked_run(project)
    path = f"{PREFIX}/runs/{ref.object_id}"
    with store.transaction() as con:
        first = append_event(con, ref, "plan_created", {"version": 1, "private_notes": "private data"})
        second = append_event(con, ref, "plan_revised", {"version": 2, "trigger": "source_unavailable"})
    response = client.get(f"{path}/events?follow=false", headers={"Last-Event-ID": str(first.sequence)})
    assert response.status_code == 200
    assert f"id: {second.sequence}" in response.text and f"id: {first.sequence}\n" not in response.text
    assert "private data" not in response.text and "plan_revised" in response.text
    assert client.get(f"/api/projects/other/runs/{ref.object_id}/events?follow=false").status_code == 403


def test_unsupported_cursor_can_recover_from_snapshot_and_worker_continues(project):
    client, store, ref = tracked_run(project)
    path = f"{PREFIX}/runs/{ref.object_id}"
    assert client.get(f"{path}/events?after=999&follow=false").status_code == 409
    assert client.get(path).json()["run_id"] == ref.object_id
    with store.transaction() as con:
        event = append_event(con, ref, "evidence_checked", {"supported": False, "reason": "unverified",
                                                            "private_conversation_url": "https://public.example/private"})
    page = client.get(f"{path}/event-page?after={event.sequence - 1}").json()
    assert page["events"][0]["sequence"] == event.sequence
    assert "private_conversation_url" not in page["events"][0]["data"]
