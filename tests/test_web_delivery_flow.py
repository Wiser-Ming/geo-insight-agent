from dataclasses import asdict
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json

import pytest
from fastapi.testclient import TestClient

from geo_insight.agent.budgets import BudgetPolicy
from geo_insight.agent.public_sources import record_public_snapshot
from geo_insight.analytics.extraction import ExtractionCandidate, ExtractionReview, ExtractionService, MentionCandidate
from geo_insight.analytics.metrics import MetricQuery, MetricService
from geo_insight.casework.acceptance import BrandCandidate, CaseService
from geo_insight.core.access import Actor, Ref, Role
from geo_insight.delivery.channel_registry import ChannelRegistry
from geo_insight.delivery.channels import CHANNEL_CHECKS, ChannelAssessmentInput, ChannelCheck, ChannelFee
from geo_insight.delivery.graph import run_collection_delivery
from geo_insight.observations.imports import ImportBatch, ImportRecord, ObservationService
from geo_insight.security.egress import PublicSnapshot
from geo_insight.web.app import WebSettings, create_app
from test_bootstrap import implementation
from test_imports import make_obs, project, raw
from test_web_case import ORIGIN, PREFIX, TOKEN, authenticate

NAME = "测试机构"
URL = "https://brand.example/service"
CASE_ORIGIN = ORIGIN


def _approve(store, actor, observation, names):
    service = ExtractionService(store)
    picks = [MentionCandidate(name, "firm", f"{name}是候选。", "recommended") for name in names]
    draft = service.stage_extraction(actor, observation, ExtractionCandidate(tuple(picks)))
    reviewer = Actor(actor.project_id, "fixture-reviewer", Role.REVIEWER)
    service.review_extraction(reviewer, draft, ExtractionReview("approve", "fixture review"))


def _seed(project, names=(NAME,), *, site=True, delivery=True, run_id="run-1", citations=()):
    store, actor, questions = project
    answer = "；".join(f"{name}是候选。" for name in names) if names else "未点名具体机构。"
    observation = make_obs(f"{run_id}-sample", answer=answer)
    observation["source_type"] = "consumer_web"
    if citations:
        observation["visible_citation_state"] = "panel_observed"
        observation["visible_citations"] = [{"ordinal": index, "url": url} for index, url in enumerate(citations, 1)]
    imported = ObservationService(store).import_batch(
        actor, ImportBatch(run_id, questions, "formal", (ImportRecord(raw(observation)),)),
    ).observations[0]
    with store.transaction() as con:
        con.execute("INSERT INTO runs(project_id, run_id, snapshot, policy, policy_digest, overrun) "
                    "VALUES (?, ?, ?, ?, ?, 0)",
                    (actor.project_id, run_id, json.dumps(asdict(questions)), "{}", "0" * 64))
        con.execute("INSERT INTO collection_runs(project_id, run_id, plan, mode, state) VALUES (?, ?, ?, ?, ?)",
                    (actor.project_id, run_id,
                     json.dumps({"question_set": asdict(questions),
                                 "slots": [{"slot_id": f"{run_id}-slot-1", "position": 1,
                                            "question_id": "Q01",
                                            "prompt": observation["exact_prompt"], "round_no": 1}]}),
                     "browser_live", "complete"))
        con.execute("INSERT INTO collection_slots(project_id, run_id, slot_id, position, state, intent_at, "
                    "observation_id) VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (actor.project_id, run_id, f"{run_id}-slot-1", 1, "imported",
                     observation["captured_at"], imported.object_id))
    policy = BudgetPolicy(tasks=12, tools=12, run_seconds=600, task_seconds=60,
                          external_seconds=60, web_seconds=60, cost_limit_micros=0)
    policy_json = json.dumps(asdict(policy), sort_keys=True)
    with store.transaction() as con:
        con.execute("UPDATE runs SET policy=?, policy_digest=? WHERE project_id=? AND run_id=?",
                    (policy_json, sha256(policy_json.encode()).hexdigest(), actor.project_id, run_id))
    if ExtractionService(store).current(actor, imported) is None:
        _approve(store, actor, imported, names)
    snapshot = MetricService(store).compute_metrics(actor, MetricQuery(
        questions, "formal", "快速", collection_run_id=run_id, source_type="consumer_web",
    )).ref
    research = {"run_id": run_id, "snapshot": asdict(snapshot), "stop_reason": "enough_evidence",
                "gaps": [], "selected_tools": []}
    with store.transaction() as con:
        con.execute("INSERT INTO collection_research (project_id, run_id, metric_id, result) VALUES (?, ?, ?, ?)",
                    (actor.project_id, run_id, snapshot.object_id, json.dumps(research)))
    if site:
        record_public_snapshot(store, actor, PublicSnapshot(
            URL, URL,
            ('<title>测试机构服务说明</title><h1>家事服务说明</h1>'
             '<p>提供婚姻家事法律咨询与资料准备说明。</p>'
             '<a href="https://brand.example/contact">咨询入口</a>').encode(),
            "text/html", 200, (),
        ))
    run = Ref(actor.project_id, "run", run_id, 1)
    if delivery:
        partial = run_collection_delivery(store, actor, run, research, "browser_live")
        with store.transaction() as con:
            con.execute("UPDATE collection_research SET delivery=? WHERE project_id=? AND run_id=?",
                        (json.dumps(partial, ensure_ascii=False), actor.project_id, run_id))
    return imported, snapshot


def _seed_multi(project, samples):
    """samples: (answer, names, approve) with one observation and slot each."""
    store, actor, questions = project
    records = []
    for index, (answer, _names, _approve) in enumerate(samples, start=1):
        observation = make_obs(f"run-sample-{index}", answer=answer)
        observation["source_type"] = "consumer_web"
        records.append(ImportRecord(raw(observation)))
    refs = ObservationService(store).import_batch(
        actor, ImportBatch("run", questions, "formal", tuple(records)),
    ).observations
    with store.transaction() as con:
        con.execute("INSERT INTO runs(project_id, run_id, snapshot, policy, policy_digest, overrun) "
                    "VALUES (?, ?, ?, ?, ?, 0)",
                    (actor.project_id, "run-1", json.dumps(asdict(questions)), "{}", "0" * 64))
        con.execute("INSERT INTO collection_runs(project_id, run_id, plan, mode, state) VALUES (?, ?, ?, ?, ?)",
                    (actor.project_id, "run-1", json.dumps({"question_set": asdict(questions)}),
                     "browser_live", "complete"))
        for index, (ref, sample) in enumerate(zip(refs, samples), start=1):
            answer, _names, _approve = sample
            con.execute("INSERT INTO collection_slots(project_id, run_id, slot_id, position, state, "
                        "intent_at, observation_id) VALUES (?, ?, ?, ?, ?, ?, ?)",
                        (actor.project_id, "run-1", f"slot-{index}", index, "imported",
                         "2026-11-30T00:00:00+00:00", ref.object_id))
    policy = BudgetPolicy(tasks=12, tools=12, run_seconds=600, task_seconds=60,
                          external_seconds=60, web_seconds=60, cost_limit_micros=0)
    policy_json = json.dumps(asdict(policy), sort_keys=True)
    with store.transaction() as con:
        con.execute("UPDATE runs SET policy=?, policy_digest=? WHERE project_id=? AND run_id=?",
                    (policy_json, sha256(policy_json.encode()).hexdigest(), actor.project_id, "run-1"))
    for ref, (_answer, names, approve) in zip(refs, samples):
        if not names:
            continue
        picks = [MentionCandidate(name, "firm", f"{name}是候选。", "recommended") for name in names]
        service = ExtractionService(store)
        draft = service.stage_extraction(actor, ref, ExtractionCandidate(tuple(picks)))
        if approve:
            reviewer = Actor(actor.project_id, "fixture-reviewer", Role.REVIEWER)
            service.review_extraction(reviewer, draft, ExtractionReview("approve", "fixture review"))
    snapshot = MetricService(store).compute_metrics(actor, MetricQuery(
        questions, "formal", "快速", collection_run_id="run-1", source_type="consumer_web",
    )).ref
    research = {"run_id": "run-1", "snapshot": asdict(snapshot), "stop_reason": "enough_evidence",
                "gaps": [], "selected_tools": []}
    with store.transaction() as con:
        con.execute("INSERT INTO collection_research (project_id, run_id, metric_id, result) VALUES (?, ?, ?, ?)",
                    (actor.project_id, "run-1", snapshot.object_id, json.dumps(research)))
    record_public_snapshot(store, actor, PublicSnapshot(
        URL, URL, b"<title>Service</title><h1>Service</h1><p>Body</p>", "text/html", 200, ()))
    run = Ref(actor.project_id, "run", "run-1", 1)
    partial = run_collection_delivery(store, actor, run, research, "browser_live")
    with store.transaction() as con:
        con.execute("UPDATE collection_research SET delivery=? WHERE project_id=? AND run_id=?",
                    (json.dumps(partial, ensure_ascii=False), actor.project_id, "run-1"))
    return refs, snapshot


def _client(store):
    app = create_app(WebSettings(store.path.parent, CASE_ORIGIN, "case", TOKEN), store)
    client = TestClient(app, base_url=CASE_ORIGIN)
    return client, authenticate(client)


def test_scoped_channel_registration_keeps_a_after_b(project):
    store, actor, _ = project
    a, b = "scope-a", "scope-b"
    _seed(project, run_id=a, delivery=False)
    _seed(project, names=("同域第二机构",), run_id=b, delivery=False)
    target_a = CaseService(store).confirm_run_target(actor, a, NAME, URL)
    target_b = CaseService(store).confirm_run_target(actor, b, "同域第二机构", URL)
    client, headers = _client(store)
    payload = {"channel_id": "official-website", "channel_kind": "own_channel", "public_entry": URL,
               "idempotency_key": "register", "checks": {}}

    def register(run):
        response = client.post(f"{PREFIX}/geo-runs/{run}/channels", headers=headers, json=payload)
        assert response.status_code == 200, response.text
        return Ref(**response.json()["channel"])

    first = register(a)
    second = register(b)
    assert first != second
    assert register(a) == first
    registry = ChannelRegistry(store)
    assert registry.latest_for_target(actor, "official-website", target_a)[0] == first
    assert registry.latest_for_target(actor, "official-website", target_b)[0] == second
    assert registry.history(actor, "official-website") == [first, second]
    conflict = client.post(f"{PREFIX}/geo-runs/{a}/channels", headers=headers,
                           json={**payload, "restrictions": ["changed"]})
    assert conflict.status_code == 409


def test_channel_post_requires_current_target_and_operator(project):
    store, actor, _ = project
    _seed(project, delivery=False)
    client, headers = _client(store)
    path = f"{PREFIX}/geo-runs/run-1/channels"
    payload = {"channel_id": "official-website", "channel_kind": "own_channel", "public_entry": URL}
    unconfirmed = client.post(path, headers=headers, json=payload)
    assert unconfirmed.status_code == 409
    target = CaseService(store).confirm_run_target(actor, "run-1", NAME, URL)
    assert client.post(path, json=payload, headers={"Origin": CASE_ORIGIN}).status_code == 403
    foreign = {**asdict(target), "project_id": "another-project"}
    assert client.post(path, headers=headers, json={**payload, "target": foreign}).status_code == 403
    assert client.post(path, headers=headers, json={
        **payload, "checks": {"official_rules": {"state": "unknown", "evidence": {
            "project_id": "another-project", "kind": "raw_evidence", "object_id": "f" * 64, "revision": 1,
        }}},
    }).status_code == 403
    with store.transaction() as con:
        con.execute("INSERT INTO project_members VALUES (?, ?, ?)", (actor.project_id, "r6-reviewer", "reviewer"))
    review_token = "r6-distinct-review-token"
    reviewer = TestClient(create_app(WebSettings(
        store.path.parent, CASE_ORIGIN, actor.project_id, TOKEN,
        reviewer_id="r6-reviewer", reviewer_token=review_token,
    ), store), base_url=CASE_ORIGIN)
    review_login = reviewer.post("/session", headers={"Origin": CASE_ORIGIN}, json={"token": review_token})
    assert review_login.json()["role"] == "legal_reviewer"
    assert reviewer.post(path, json=payload, headers={
        "Origin": CASE_ORIGIN, "X-CSRF-Token": review_login.json()["csrf"],
    }).status_code == 403
    assert ChannelRegistry(store).history(actor, "official-website") == []


def _registered_check(evidence, **changes):
    return {"state": "confirmed", "evidence": asdict(evidence),
            "checked_at": (datetime.now(timezone.utc) - timedelta(minutes=5)).isoformat(), **changes}


def _authority_file(store, monkeypatch, sources):
    config = store.path.parent / "tested-channel-authority.json"
    config.write_text(json.dumps({"project_id": "case", "sources": sources}), encoding="utf-8")
    monkeypatch.setenv("GEO_CHANNEL_AUTHORITY_FILE", str(config))


def _decisions(quotes):
    return {field: {"state": "confirmed", "excerpt": excerpt} for field, excerpt in quotes.items()}


def test_public_content_and_untrusted_archive_cannot_verify_publishing(project):
    store, actor, _ = project
    _seed(project, delivery=False)
    CaseService(store).confirm_run_target(actor, "run-1", NAME, URL)
    client, headers = _client(store)
    forged = record_public_snapshot(store, actor, PublicSnapshot(
        URL, URL, ("<p>发布入口 " + URL + "</p>").encode(), "text/html", 200, ()))
    response = client.post(f"{PREFIX}/geo-runs/run-1/channels", headers=headers, json={
        "channel_id": "official-website", "channel_kind": "own_channel", "public_entry": URL,
        "publisher_entry": URL, "checks": {"publish_path": _registered_check(forged)},
        "issuer_proof": {"checks": {"publish_path": "发布入口 " + URL}},
    })
    assert response.status_code == 200, response.text
    registered, _ = ChannelRegistry(store).read(actor, Ref(**response.json()["channel"]))
    assert registered.checks["publish_path"].state == "unknown"


def test_cross_domain_channel_needs_authority_on_both_sides(project, monkeypatch):
    store, actor, _ = project
    _seed(project, delivery=False)
    CaseService(store).confirm_run_target(actor, "run-1", NAME, URL)
    publisher = "https://platform.example/editor"
    rule = f"发布入口 {publisher}"
    evidence = record_public_snapshot(store, actor, PublicSnapshot(publisher, publisher, rule.encode(), "text/html", 200, ()))
    _authority_file(store, monkeypatch, [{"channel_id": "official-website", "issuer": "平台服务",
        "url": publisher, "sha256": evidence.object_id, "fields": ["publish_path"],
        "decisions": _decisions({"publish_path": rule})}])
    client, headers = _client(store)
    registered = client.post(f"{PREFIX}/geo-runs/run-1/channels", headers=headers, json={
        "channel_id": "official-website", "channel_kind": "own_channel", "public_entry": URL,
        "publisher_entry": publisher, "checks": {"publish_path": _registered_check(
            evidence, conditions=["association=brand.example 平台提供编辑入口"])},
        "issuer_proof": {"checks": {"publish_path": rule}},
    })
    assert registered.status_code == 200, registered.text
    request, _ = ChannelRegistry(store).read(actor, Ref(**registered.json()["channel"]))
    assert request.checks["publish_path"].state == "unknown"


def test_target_confirmation_at_the_service_boundary_rejects_a_second_identity(project):
    store, actor, _ = project
    _seed(project, delivery=False)
    cases = CaseService(store)
    first = cases.confirm_run_target(actor, "run-1", NAME, URL)
    with pytest.raises(ValueError, match="different target"):
        cases.confirm_run_target(actor, "run-1", "不同机构", URL)
    assert cases.confirm_run_target(actor, "run-1", NAME, URL) == first


@pytest.mark.parametrize("link_style", ["text", "anchor", "embedded", "truncated"])
def test_cross_domain_channel_requires_exact_official_delegation(project, monkeypatch, link_style):
    store, actor, _ = project
    _seed(project, delivery=False)
    target = CaseService(store).confirm_run_target(actor, "run-1", NAME, URL)
    owner_rule = "https://brand.example/authorization"
    provider_rule = "https://platform.example/official"
    entry = "https://platform.example/editor"
    cited = f"https://platform.example/about?next={entry}" if link_style == "embedded" else entry
    owner_quote = f"{NAME} 委托 平台服务， 发布入口 {cited}"
    provider_quote = f"平台服务为 {NAME} 提供 发布入口 {cited}"
    owner_html, provider_html = owner_quote, provider_quote
    if link_style == "anchor":
        owner_html, provider_html = (quote.replace(f"发布入口 {cited}", f'<a href="{cited}">发布入口</a>')
                                     for quote in (owner_quote, provider_quote))
    elif link_style == "truncated":
        owner_html, provider_html = (f"{quote}-preview" for quote in (owner_quote, provider_quote))
    owner = record_public_snapshot(store, actor, PublicSnapshot(
        owner_rule, owner_rule, owner_html.encode(), "text/html", 200, ()))
    provider = record_public_snapshot(store, actor, PublicSnapshot(
        provider_rule, provider_rule, provider_html.encode(), "text/html", 200, ()))
    _authority_file(store, monkeypatch, [
        {"channel_id": "official-website", "issuer": NAME, "url": owner_rule,
         "sha256": owner.object_id, "target_id": target.object_id, "fields": ["association"],
         "decisions": _decisions({"association": owner_quote})},
        {"channel_id": "official-website", "issuer": "平台服务", "url": provider_rule,
         "sha256": provider.object_id, "target_id": target.object_id, "fields": ["association", "publish_path"],
         "decisions": _decisions(dict.fromkeys(("association", "publish_path"), provider_quote))},
    ])
    client, headers = _client(store)
    registered = client.post(f"{PREFIX}/geo-runs/run-1/channels", headers=headers, json={
        "channel_id": "official-website", "channel_kind": "own_channel", "public_entry": URL,
        "publisher_entry": entry, "checks": {"publish_path": _registered_check(provider)},
        "issuer_proof": {"checks": {"publish_path": provider_quote}, "association": {
            "owner_evidence": asdict(owner), "owner_excerpt": owner_quote,
            "provider_evidence": asdict(provider), "provider_excerpt": provider_quote,
        }},
    })
    assert registered.status_code == 200, registered.text
    refreshed = client.post(f"{PREFIX}/geo-runs/run-1/delivery/refresh", headers=headers, json={})
    assert refreshed.status_code == 200, refreshed.text
    own = refreshed.json()["publishing_channels"][0]
    if link_style in {"embedded", "truncated"}:
        assert own["publisher_entry"] is None and own["publisher_entry_state"] == "unknown"
    else:
        assert own["publisher_entry"] == entry and own["publisher_entry_state"] == "verified"
    assert own["channel_ref"] == registered.json()["channel"]


def test_private_management_proof_keeps_submission_email_out_of_public_report(project, monkeypatch):
    store, actor, _ = project
    _seed(project, delivery=False)
    target = CaseService(store).confirm_run_target(actor, "run-1", NAME, URL)
    rules = "https://journal.example/private"
    mailbox = "private-intake@journal.example"
    quote = f"投稿邮箱 {mailbox}"
    evidence = record_public_snapshot(store, actor, PublicSnapshot(
        rules, rules, quote.encode(), "text/html", 200, ()))
    _authority_file(store, monkeypatch, [{"channel_id": "journal", "issuer": "内部凭证",
        "url": rules, "sha256": evidence.object_id, "target_id": target.object_id,
        "private": True, "fields": ["publish_path"], "decisions": _decisions({"publish_path": quote})}])
    client, headers = _client(store)
    registered = client.post(f"{PREFIX}/geo-runs/run-1/channels", headers=headers, json={
        "channel_id": "journal", "channel_kind": "third_party", "submission_method": mailbox,
        "checks": {"publish_path": _registered_check(evidence)},
        "issuer_proof": {"checks": {"publish_path": quote}},
    })
    assert registered.status_code == 200
    result = client.post(f"{PREFIX}/geo-runs/run-1/delivery/refresh", headers=headers, json={})
    channel = next(ch for ch in result.json()["publishing_channels"] if ch["channel_id"] == "journal")
    assert channel["checks"]["publish_path"]["state"] == "confirmed"
    assert channel["submission_method"] is None and mailbox not in result.text


def test_third_party_submission_is_shown_with_pending_review(project, monkeypatch):
    store, actor, _ = project
    _seed(project, delivery=False, citations=("https://legal.example/practice",))
    CaseService(store).confirm_run_target(actor, "run-1", NAME, URL)
    rules, email = "https://publisher.example/call?token=PRIVATE-Q", "submissions@publisher.example"
    rule, fee_excerpt = "律师实务投稿规则", "不收审稿与版面费"
    path = f"投稿邮箱 {email}"
    evidence = record_public_snapshot(store, actor, PublicSnapshot(
        rules, rules, f"<h1>{rule}</h1><p>{path}</p><p>{fee_excerpt}</p>".encode(), "text/html", 200, ()))
    decisions = _decisions({"official_rules": rule, "publish_path": path, "fees": fee_excerpt})
    decisions["fees"]["fee"] = {"kind": "free", "currency": "CNY", "minimum_minor": 0,
                                "maximum_minor": 0, "unit": "article", "scope": "all"}
    _authority_file(store, monkeypatch, [{"channel_id": "journal-1", "issuer": "受控专业期刊",
        "url": rules, "title": rule, "sha256": evidence.object_id, "fields": ["official_rules", "publish_path", "fees"],
        "decisions": decisions}])
    client, headers = _client(store)
    registered = client.post(f"{PREFIX}/geo-runs/run-1/channels", headers=headers, json={
        "channel_id": "journal-1", "channel_kind": "third_party", "platform": "受控专业期刊",
        "public_entry": rules, "submission_method": email,
        "checks": {"official_rules": _registered_check(evidence), "publish_path": _registered_check(evidence)},
        "fees": {"kind": "free", "currency": "CNY", "minimum_minor": 0, "maximum_minor": 0, "unit": "article",
                 "verification": _registered_check(evidence)},
        "process_steps": ["联系 private@hidden.example，等待人审"],
        "issuer_proof": {"checks": {"official_rules": rule, "publish_path": path, "fees": fee_excerpt}},
    })
    assert registered.status_code == 200, registered.text
    result = client.post(f"{PREFIX}/geo-runs/run-1/delivery/refresh", headers=headers, json={})
    assert result.status_code == 200, result.text
    details = result.json()
    assert {item["channel_role"] for item in details["publishing_channels"]} == {
        "own_channel", "third_party_submission", "observed_source",
    }
    observed = next(item for item in details["publishing_channels"] if item["channel_role"] == "observed_source")
    assert observed["state"] == "reference_only"
    journal = next(channel for channel in details["publishing_channels"] if channel["channel_id"] == "journal-1")
    assert journal["channel_ref"] == registered.json()["channel"]
    assert journal["official_rules_title"] == rule
    assert journal["official_rules_page"] is None and journal["public_entry"] is None
    assert journal["checks"]["official_rules"]["evidence"] == asdict(evidence)
    private_read = client.get(f"{PREFIX}/channels/journal-1?revision=1", headers=headers)
    assert private_read.status_code == 200
    assert private_read.json()["verified_sources"]["official_rules"]["url"] == rules
    assert journal["submission_method"] == email and journal["publisher_entry"] is None
    assert journal["fee_state"] == "confirmed" and journal["fee"]["maximum_minor"] == 0
    assert journal["checks"]["owner_authorization"]["state"] == "unknown"
    assert details["status"]["professional_review"] == "pending_review"
    assert details["status"]["publishability"] == "conditional"
    assert "PRIVATE-Q" not in result.text and "private@hidden.example" not in result.text


def test_unverified_fee_values_stay_out_of_the_public_report(project):
    store, actor, _ = project
    _seed(project, delivery=False)
    CaseService(store).confirm_run_target(actor, "run-1", NAME, URL)
    client, headers = _client(store)
    registered = client.post(f"{PREFIX}/geo-runs/run-1/channels", headers=headers, json={
        "channel_id": "journal-1", "channel_kind": "third_party", "platform": "费用待核期刊",
        "fees": {"kind": "range", "currency": "internal@hidden.example", "unit": "article",
                 "minimum_minor": 1, "maximum_minor": 5, "verification": {"state": "unknown"}},
    })
    assert registered.status_code == 200, registered.text
    result = client.post(f"{PREFIX}/geo-runs/run-1/delivery/refresh", headers=headers, json={})
    assert result.status_code == 200, result.text
    channel = next(item for item in result.json()["publishing_channels"] if item["channel_id"] == "journal-1")
    assert channel["fee_state"] == "unknown" and channel["fee"]["maximum_minor"] is None
    assert "internal@hidden.example" not in result.text


def test_workbench_lists_candidates_then_confirms_and_delivers(project):
    store, actor, _ = project
    _seed(project)
    client, headers = _client(store)

    before = client.get(f"{PREFIX}/geo-runs/run-1/target", headers=headers)
    assert before.status_code == 200
    state = before.json()
    assert state["target"] is None
    assert state["delivery_state"] == "partial"
    assert state["candidates"][0]["name"] == NAME
    assert state["candidates"][0]["mentions"] == 1

    confirmed = client.post(f"{PREFIX}/geo-runs/run-1/target", headers=headers,
                            json={"name": NAME, "website": URL})
    assert confirmed.status_code == 200
    detail = client.get(f"{PREFIX}/geo-runs/run-1", headers=headers).json()
    assert detail["delivery"]["state"] == "ready_for_review"
    kinds = {item["kind"] for item in detail["delivery"]["artifacts"]}
    assert kinds == {"content", "website"}
    report = client.get(f"{PREFIX}/geo-runs/run-1/delivery", headers=headers)
    assert report.status_code == 200
    assert report.json()["target"]["name"] == NAME
    after = client.get(f"{PREFIX}/geo-runs/run-1/target", headers=headers).json()
    assert after["target"]["name"] == NAME
    assert after["delivery_state"] == "ready_for_review"


def test_registered_channel_evidence_refreshes_an_existing_report(project, monkeypatch):
    store, actor, _ = project
    _seed(project)
    client, headers = _client(store)
    confirmed = client.post(f"{PREFIX}/geo-runs/run-1/target", headers=headers,
                            json={"name": NAME, "website": URL})
    assert confirmed.status_code == 200
    publisher = "https://brand.example/admin/editor"
    path_text = f"发布入口 {publisher}"
    fee_text = "不收审稿与版面费"
    rules_text = "官方渠道规则"
    study_text = "本人同意研究采样"
    authorization = f"{NAME} 授权此项目在官网发布"
    quotes = {**dict.fromkeys(CHANNEL_CHECKS, rules_text), "publish_path": path_text,
              "fees": fee_text, "owner_authorization": authorization}
    rules = record_public_snapshot(store, actor, PublicSnapshot(
        publisher, publisher, "".join(f"<p>{part}</p>" for part in (*quotes.values(), study_text)).encode(),
        "text/html", 200, ()))
    decisions = _decisions(quotes)
    decisions["fees"]["fee"] = {"kind": "free", "currency": "CNY", "minimum_minor": 0,
                                "maximum_minor": 0, "unit": "article", "scope": "all"}
    _authority_file(store, monkeypatch, [{
        "channel_id": "official-website", "issuer": NAME, "url": publisher,
        "sha256": rules.object_id, "target_id": confirmed.json()["target"]["object_id"],
        "fields": list(CHANNEL_CHECKS) + ["fees"],
        "purpose": "project_publication", "decisions": decisions,
    }])
    client, headers = _client(store)
    conditions = (f"publisher_entry={publisher}", "channel=official-website",
                  "note=HTTPS://brand.example/private?next=https://inner.example/q?mark=INNERQ'x#frag，说明")
    check = _registered_check(rules, conditions=conditions)
    endpoint = f"{PREFIX}/geo-runs/run-1/channels"
    forged = client.post(endpoint, headers=headers, json={
        "channel_id": "official-website", "channel_kind": "own_channel", "public_entry": URL,
        "checks": {"owner_authorization": check, "account_access": {**check, "state": "denied"}},
        "issuer_proof": {"checks": {"owner_authorization": study_text, "account_access": rules_text}},
    })
    assert forged.status_code == 200, forged.text
    attempted, _ = ChannelRegistry(store).read(actor, Ref(**forged.json()["channel"]))
    assert attempted.checks["owner_authorization"].state == attempted.checks["account_access"].state == "unknown"
    registered = client.post(endpoint, headers=headers, json={
        "channel_id": "official-website", "channel_kind": "own_channel", "public_entry": URL,
        "publisher_entry": publisher, "checks": dict.fromkeys(CHANNEL_CHECKS, check),
        "fees": {"kind": "free", "currency": "CNY", "minimum_minor": 0, "maximum_minor": 0, "unit": "article",
                 "verification": check},
        "issuer_proof": {"checks": quotes},
    })
    assert registered.status_code == 200, registered.text
    refreshed = client.post(f"{PREFIX}/geo-runs/run-1/delivery/refresh", headers=headers, json={})
    assert refreshed.status_code == 200
    own = refreshed.json()["publishing_channels"][0]
    assert own["publisher_entry"] == publisher
    assert own["state"] == "eligible", own
    assert refreshed.json()["report"]["status"]["channel_access"] == "eligible"
    assert refreshed.json()["report"]["status"]["professional_review"] == "pending_review"
    assert refreshed.json()["report"]["status"]["publishability"] == "conditional"
    serialized = json.dumps(refreshed.json(), ensure_ascii=False)
    assert "INNERQ" not in serialized and "inner.example" not in serialized and "#frag" not in serialized


def test_no_candidate_run_still_accepts_an_operator_target(project):
    store, actor, _ = project
    _seed(project, names=())
    client, headers = _client(store)
    state = client.get(f"{PREFIX}/geo-runs/run-1/target", headers=headers).json()
    assert state["candidates"] == []
    response = client.post(f"{PREFIX}/geo-runs/run-1/target", headers=headers,
                           json={"name": NAME, "website": URL})
    assert response.status_code == 200
    detail = client.get(f"{PREFIX}/geo-runs/run-1", headers=headers).json()
    assert detail["delivery"]["state"] == "ready_for_review"


def test_multiple_candidates_require_explicit_confirmation(project):
    store, actor, _ = project
    _seed(project, names=("甲机构", "乙机构"))
    client, headers = _client(store)
    state = client.get(f"{PREFIX}/geo-runs/run-1/target", headers=headers).json()
    assert {item["name"] for item in state["candidates"]} == {"甲机构", "乙机构"}
    assert state["target"] is None
    assert state["delivery_state"] == "partial"
    response = client.post(f"{PREFIX}/geo-runs/run-1/target", headers=headers,
                           json={"name": "甲机构", "website": URL})
    assert response.status_code == 200
    detail = client.get(f"{PREFIX}/geo-runs/run-1", headers=headers).json()
    assert detail["delivery"]["report"]["target"]["name"] == "甲机构"


def test_website_capture_failure_keeps_target_unconfirmed(project, monkeypatch):
    store, actor, _ = project
    _seed(project, site=False)
    module = implementation("web.geo_runs")

    class FailingReader:
        def fetch(self, *_args, **_kwargs):
            raise TimeoutError("fixture timeout")

    monkeypatch.setattr(module, "PublicReader", lambda: FailingReader())
    client, headers = _client(store)
    response = client.post(f"{PREFIX}/geo-runs/run-1/target", headers=headers,
                           json={"name": NAME, "website": URL})
    assert response.status_code == 400
    assert "website_capture_failed" in response.json()["detail"]
    state = client.get(f"{PREFIX}/geo-runs/run-1/target", headers=headers).json()
    assert state["target"] is None
    detail = client.get(f"{PREFIX}/geo-runs/run-1", headers=headers).json()
    assert detail["delivery"]["state"] == "partial"


def test_duplicate_confirmation_is_idempotent(project, monkeypatch):
    store, actor, _ = project
    _seed(project, site=False)
    module = implementation("web.geo_runs")

    def reused(*_args, **_kwargs):
        raise AssertionError("A captured official site must be reused, not fetched again")

    monkeypatch.setattr(module, "PublicReader", reused)
    # Pre-record the site so the web flow does not touch the network.
    record_public_snapshot(store, actor, PublicSnapshot(
        URL, URL,
        ('<title>测试机构服务说明</title><h1>家事服务说明</h1>'
         '<p>提供婚姻家事法律咨询与资料准备说明。</p>'
         '<a href="https://brand.example/contact">咨询入口</a>').encode(),
        "text/html", 200, ()))
    client, headers = _client(store)
    first = client.post(f"{PREFIX}/geo-runs/run-1/target", headers=headers, json={"name": NAME, "website": URL})
    second = client.post(f"{PREFIX}/geo-runs/run-1/target", headers=headers, json={"name": NAME, "website": URL})
    assert first.status_code == second.status_code == 200
    assert first.json()["target"] == second.json()["target"]
    detail = client.get(f"{PREFIX}/geo-runs/run-1", headers=headers).json()
    assert detail["delivery"]["state"] == "ready_for_review"
    assert len(detail["delivery"]["artifacts"]) == 2


def test_restart_continues_partial_delivery_for_a_confirmed_target(project):
    import asyncio

    from geo_insight.agent.supervisor import continue_browser_research

    store, actor, _ = project
    _seed(project)
    client, headers = _client(store)
    assert client.post(f"{PREFIX}/geo-runs/run-1/target", headers=headers,
                       json={"name": NAME, "website": URL}).status_code == 200
    with store.transaction() as con:
        con.execute("UPDATE collection_research SET delivery=? WHERE project_id=? AND run_id=?",
                    (json.dumps({"state": "partial", "artifacts": [], "blocked": ["target_confirmation"],
                                 "strategies": [], "report": None}), actor.project_id, "run-1"))
    asyncio.run(continue_browser_research(store, actor, Ref(actor.project_id, "run", "run-1", 1)))
    detail = client.get(f"{PREFIX}/geo-runs/run-1", headers=headers).json()
    assert detail["delivery"]["state"] == "ready_for_review"


def test_dual_snapshots_keep_target_and_delivery_on_the_research_version(project):
    store, actor, _ = project
    _, snapshot = _seed(project)
    with store.connection() as con:
        row = con.execute("SELECT payload FROM metric_snapshots WHERE project_id=? AND metric_id=?",
                          (actor.project_id, snapshot.object_id)).fetchone()
    payload = json.loads(row["payload"])
    payload["method_version"] = "collection-observation-v3-superseded"
    second = "f" * 64
    with store.transaction() as con:
        con.execute("INSERT INTO metric_snapshots (project_id, metric_id, payload) VALUES (?, ?, ?)",
                    (actor.project_id, second, json.dumps(payload)))
    client, headers = _client(store)
    state = client.get(f"{PREFIX}/geo-runs/run-1/target", headers=headers).json()
    assert state["snapshot"]["object_id"] == snapshot.object_id
    assert client.post(f"{PREFIX}/geo-runs/run-1/target", headers=headers,
                       json={"name": NAME, "website": URL}).status_code == 200
    detail = client.get(f"{PREFIX}/geo-runs/run-1", headers=headers).json()
    assert detail["delivery"]["report"]["snapshot"]["object_id"] == snapshot.object_id
    with store.connection() as con:
        candidate = con.execute("SELECT payload FROM brand_candidates WHERE project_id=?",
                                (actor.project_id,)).fetchone()
    assert json.loads(candidate["payload"])["metric_scope"]["object_id"] == snapshot.object_id


def test_cold_www_site_read_uses_the_run_budget_and_follows_redirect(project, monkeypatch):
    store, actor, _ = project
    _seed(project, site=False)
    module = implementation("web.geo_runs")

    class Reader:
        def __init__(self):
            self.urls = []

        def fetch(self, url, _hosts, _seconds):
            self.urls.append(url)
            return PublicSnapshot(url, "https://brand.example/service",
                                  b"<title>Service</title><h1>Service</h1><p>Body text</p>"
                                  b'<a href="https://brand.example/contact">Contact</a>',
                                  "text/html", 200, ())

    reader = Reader()
    monkeypatch.setattr(module, "PublicReader", lambda: reader)
    with store.connection() as con:
        before_runs = con.execute("SELECT COUNT(*) FROM runs").fetchone()[0]
        before_attempts = con.execute(
            "SELECT COUNT(*) FROM run_attempts WHERE project_id='case' AND run_id='run-1'").fetchone()[0]
    client, headers = _client(store)
    response = client.post(f"{PREFIX}/geo-runs/run-1/target", headers=headers,
                           json={"name": NAME, "website": "https://www.brand.example/service"})
    assert response.status_code == 200
    assert reader.urls == ["https://www.brand.example/service"]
    with store.connection() as con:
        read = con.execute("SELECT requested_url, final_url FROM public_source_reads "
                           "WHERE project_id='case' AND requested_url LIKE 'https://www.%'").fetchone()
        after_runs = con.execute("SELECT COUNT(*) FROM runs").fetchone()[0]
        after_attempts = con.execute(
            "SELECT COUNT(*) FROM run_attempts WHERE project_id='case' AND run_id='run-1'").fetchone()[0]
    assert read["final_url"] == "https://brand.example/service"
    assert after_runs == before_runs
    assert after_attempts == before_attempts + 1
    detail = client.get(f"{PREFIX}/geo-runs/run-1", headers=headers).json()
    assert detail["delivery"]["state"] == "ready_for_review"


def test_partial_site_scope_reads_only_missing_pages(project, monkeypatch):
    store, actor, _ = project
    _seed(project, site=True)
    module = implementation("web.geo_runs")

    class Reader:
        def __init__(self):
            self.urls = []

        def fetch(self, url, _hosts, _seconds):
            self.urls.append(url)
            return PublicSnapshot(url, url, b"<title>Team</title><h1>Team</h1><p>Body</p>",
                                  "text/html", 200, ())

    reader = Reader()
    monkeypatch.setattr(module, "PublicReader", lambda: reader)
    client, headers = _client(store)
    response = client.post(f"{PREFIX}/geo-runs/run-1/target", headers=headers,
                           json={"name": NAME, "website": URL,
                                 "supporting_urls": ["https://brand.example/team"]})
    assert response.status_code == 200
    assert reader.urls == ["https://brand.example/team"]
    assert response.json()["capture_failures"] == {}
    detail = client.get(f"{PREFIX}/geo-runs/run-1", headers=headers).json()
    assert detail["delivery"]["state"] == "ready_for_review"


def test_retry_reads_only_missing_page_and_finishes(project, monkeypatch):
    store, actor, _ = project
    _seed(project, site=False)
    record_public_snapshot(store, actor, PublicSnapshot(
        URL, URL, b"<title>Service</title><h1>Service</h1><p>Readable homepage.</p>",
        "text/html", 200, ()))
    module = implementation("web.geo_runs")
    team = "https://brand.example/team"

    class Reader:
        def __init__(self):
            self.calls = []
            self.team_failed = False

        def fetch(self, url, _hosts, _seconds):
            self.calls.append(url)
            if url == team and not self.team_failed:
                self.team_failed = True
                raise TimeoutError("first team attempt")
            body = (b"<title>Team</title><h1>Service team</h1><p>Marriage team.</p>"
                    b'<a href="https://brand.example/contact">Contact</a>' if url == team
                    else b"<title>Service</title><h1>Service</h1><p>Readable homepage.</p>")
            return PublicSnapshot(url, url, body, "text/html", 200, ())

    reader = Reader()
    monkeypatch.setattr(module, "PublicReader", lambda: reader)
    client, headers = _client(store)
    first = client.post(f"{PREFIX}/geo-runs/run-1/target", headers=headers,
                        json={"name": NAME, "website": URL, "supporting_urls": [team]})
    assert first.status_code == 200
    assert first.json()["pending_urls"] == [team]
    assert first.json()["capture_failures"] == {team: "timeout"}
    assert client.get(f"{PREFIX}/geo-runs/run-1", headers=headers).json()["delivery"]["state"] == "partial"
    state = client.get(f"{PREFIX}/geo-runs/run-1/target", headers=headers).json()
    assert state["pending_urls"] == [team]
    assert state["capture_failures"] == {team: "timeout"}

    second = client.post(f"{PREFIX}/geo-runs/run-1/target", headers=headers,
                         json={"name": NAME, "website": URL, "supporting_urls": [team]})
    assert second.status_code == 200
    assert second.json()["pending_urls"] == []
    assert reader.calls == [team, team]
    detail = client.get(f"{PREFIX}/geo-runs/run-1", headers=headers).json()
    assert detail["delivery"]["state"] == "ready_for_review"
    assert detail["delivery"]["report"]["target"]["supporting_urls"] == [URL, team]
    assert client.get(f"{PREFIX}/geo-runs/run-1/delivery", headers=headers).status_code == 200

    calls = len(reader.calls)
    third = client.post(f"{PREFIX}/geo-runs/run-1/target", headers=headers,
                        json={"name": NAME, "website": URL, "supporting_urls": [team]})
    assert third.status_code == 200 and third.json()["reused"] is True
    assert len(reader.calls) == calls


def test_recovery_skips_waiting_partial_and_resumes_actionable_run(project, monkeypatch):
    from geo_insight.casework.acceptance import BrandCandidate, CaseService
    from geo_insight.web.geo_runs import collection_routes

    store, actor, _ = project
    old_observation, old_snapshot = _seed(project, run_id="run-old", site=False)
    record_public_snapshot(store, actor, PublicSnapshot(
        URL, URL, b"<title>Service</title><h1>Service</h1><p>Readable homepage.</p>",
        "text/html", 200, ()))
    module = implementation("web.geo_runs")
    missing = "https://brand.example/missing"

    class Reader:
        def __init__(self):
            self.calls = []

        def fetch(self, url, _hosts, _seconds):
            self.calls.append(url)
            raise TimeoutError("missing page")

    reader = Reader()
    monkeypatch.setattr(module, "PublicReader", lambda: reader)
    client, headers = _client(store)
    first = client.post(f"{PREFIX}/geo-runs/run-old/target", headers=headers,
                        json={"name": NAME, "website": URL, "supporting_urls": [missing]})
    assert first.status_code == 200
    assert first.json()["pending_urls"] == [missing]
    new_observation, new_snapshot = _seed(project, run_id="run-new", site=True)
    with store.connection() as con:
        digest = con.execute("SELECT raw_digest FROM public_source_reads WHERE project_id='case' "
                             "AND requested_url=? ORDER BY rowid DESC LIMIT 1", (URL,)).fetchone()["raw_digest"]
    site = Ref(actor.project_id, "raw_evidence", digest, 1)
    cases = CaseService(store)
    cases.record_candidate(actor, BrandCandidate(
        NAME, (new_observation.object_id,), URL, "verified", (URL,), (site,), new_snapshot))
    _router, recover = collection_routes(store, lambda: actor, lambda: actor)
    recover(actor)
    assert client.get(f"{PREFIX}/geo-runs/run-new", headers=headers).json()["delivery"]["state"] == "ready_for_review"
    assert client.get(f"{PREFIX}/geo-runs/run-old", headers=headers).json()["delivery"]["state"] == "partial"
    ready_artifacts = client.get(f"{PREFIX}/geo-runs/run-new", headers=headers).json()["delivery"]["artifacts"]
    recover(actor)
    assert client.get(f"{PREFIX}/geo-runs/run-new", headers=headers).json()["delivery"]["artifacts"] == ready_artifacts
    assert client.get(f"{PREFIX}/geo-runs/run-old", headers=headers).json()["delivery"]["state"] == "partial"

    record_public_snapshot(store, actor, PublicSnapshot(
        missing, missing,
        (b"<title>Practice</title><h1>Practice</h1><p>Family practice details.</p>"
         b'<a href="https://brand.example/contact">Contact</a>'), "text/html", 200, ()))
    calls = len(reader.calls)
    retried = client.post(f"{PREFIX}/geo-runs/run-old/target", headers=headers,
                          json={"name": NAME, "website": URL, "supporting_urls": [missing]})
    assert retried.status_code == 200
    assert len(reader.calls) == calls
    assert retried.status_code == 200
    assert client.get(f"{PREFIX}/geo-runs/run-old", headers=headers).json()["delivery"]["state"] == "ready_for_review"
    _router2, recover2 = collection_routes(store, lambda: actor, lambda: actor)
    recover2(actor)
    assert client.get(f"{PREFIX}/geo-runs/run-old", headers=headers).json()["delivery"]["state"] == "ready_for_review"


def test_legacy_target_without_capture_event_binds_prefetched_page(project):
    store, actor, _ = project
    imported, snapshot = _seed(project, site=False)
    record_public_snapshot(store, actor, PublicSnapshot(
        URL, URL, b"<title>Service</title><h1>Service</h1><p>Readable homepage.</p>",
        "text/html", 200, ()))
    with store.connection() as con:
        digest = con.execute("SELECT raw_digest FROM public_source_reads WHERE project_id='case' "
                             "AND requested_url=? ORDER BY rowid DESC LIMIT 1", (URL,)).fetchone()["raw_digest"]
    CaseService(store).record_candidate(actor, BrandCandidate(
        NAME, (imported.object_id,), URL, "verified", (URL,),
        (Ref(actor.project_id, "raw_evidence", digest, 1),), snapshot))
    a = "https://brand.example/a"
    record_public_snapshot(store, actor, PublicSnapshot(
        a, a, (b"<title>Practice</title><h1>Practice</h1><p>Details.</p>"
               b'<a href="https://brand.example/contact">Contact</a>'), "text/html", 200, ()))
    client, headers = _client(store)
    state = client.get(f"{PREFIX}/geo-runs/run-1/target", headers=headers).json()
    assert state["pending_urls"] == [a]
    second = client.post(f"{PREFIX}/geo-runs/run-1/target", headers=headers,
                         json={"name": NAME, "website": URL})
    assert second.status_code == 200
    assert second.json()["pending_urls"] == []
    detail = client.get(f"{PREFIX}/geo-runs/run-1", headers=headers).json()
    assert detail["delivery"]["state"] == "ready_for_review"
    assert "https://brand.example/a" in json.dumps(detail["delivery"]["artifacts"], ensure_ascii=False)


def test_batched_capture_keeps_earlier_pages_and_binds_them(project, monkeypatch):
    store, actor, _ = project
    _seed(project, site=False)
    record_public_snapshot(store, actor, PublicSnapshot(
        URL, URL, b"<title>Service</title><h1>Service</h1><p>Readable homepage.</p>",
        "text/html", 200, ()))
    a = "https://brand.example/a"
    b = "https://brand.example/b"
    module = implementation("web.geo_runs")

    class Reader:
        def __init__(self):
            self.calls = []
            self.attempts = {}

        def fetch(self, url, _hosts, _seconds):
            self.calls.append(url)
            self.attempts[url] = self.attempts.get(url, 0) + 1
            if url == a and self.attempts[url] == 1:
                raise TimeoutError("A first")
            if url == b and self.attempts[url] < 3:
                raise TimeoutError("B first")
            return PublicSnapshot(url, url,
                                  (b"<title>Page</title><h1>Practice</h1><p>Practice details.</p>"
                                   b'<a href="https://brand.example/contact">Contact</a>'),
                                  "text/html", 200, ())

    reader = Reader()
    monkeypatch.setattr(module, "PublicReader", lambda: reader)
    client, headers = _client(store)
    first = client.post(f"{PREFIX}/geo-runs/run-1/target", headers=headers,
                        json={"name": NAME, "website": URL, "supporting_urls": [a, b]})
    assert first.status_code == 200
    assert first.json()["pending_urls"] == [a, b]
    second = client.post(f"{PREFIX}/geo-runs/run-1/target", headers=headers,
                         json={"name": NAME, "website": URL, "supporting_urls": [a, b]})
    assert second.status_code == 200
    assert second.json()["pending_urls"] == [b]
    with store.connection() as con:
        digest = con.execute("SELECT raw_digest FROM public_source_reads WHERE project_id='case' "
                             "AND requested_url=?", (a,)).fetchone()["raw_digest"]
        payload = json.loads(con.execute("SELECT payload FROM brand_candidates WHERE project_id='case' "
                                         "ORDER BY rowid DESC LIMIT 1").fetchone()["payload"])
    assert digest in {item["object_id"] for item in payload["site_evidence"]}
    third = client.post(f"{PREFIX}/geo-runs/run-1/target", headers=headers,
                        json={"name": NAME, "website": URL, "supporting_urls": [a, b]})
    assert third.status_code == 200
    assert third.json()["pending_urls"] == []
    assert reader.calls == [a, b, a, b, b]
    detail = client.get(f"{PREFIX}/geo-runs/run-1", headers=headers).json()
    assert detail["delivery"]["state"] == "ready_for_review"
    with store.connection() as con:
        payload = json.loads(con.execute("SELECT payload FROM brand_candidates WHERE project_id='case' "
                                         "ORDER BY rowid DESC LIMIT 1").fetchone()["payload"])
    assert len(payload["site_evidence"]) == 3
    assert "https://brand.example/a" in json.dumps(detail["delivery"]["artifacts"], ensure_ascii=False)
    calls = len(reader.calls)
    fourth = client.post(f"{PREFIX}/geo-runs/run-1/target", headers=headers,
                         json={"name": NAME, "website": URL, "supporting_urls": [a, b]})
    assert fourth.status_code == 200
    assert len(reader.calls) == calls


def test_prefetched_page_is_bound_without_a_new_read(project, monkeypatch):
    store, actor, _ = project
    _seed(project, site=False)
    record_public_snapshot(store, actor, PublicSnapshot(
        URL, URL, b"<title>Service</title><h1>Service</h1><p>Readable homepage.</p>",
        "text/html", 200, ()))
    a = "https://brand.example/a"
    module = implementation("web.geo_runs")

    class Reader:
        def __init__(self):
            self.calls = []

        def fetch(self, url, *_args, **_kwargs):
            self.calls.append(url)
            raise TimeoutError("A unavailable during the first attempt")

    reader = Reader()
    monkeypatch.setattr(module, "PublicReader", lambda: reader)
    client, headers = _client(store)
    first = client.post(f"{PREFIX}/geo-runs/run-1/target", headers=headers,
                        json={"name": NAME, "website": URL, "supporting_urls": [a]})
    assert first.status_code == 200

    record_public_snapshot(store, actor, PublicSnapshot(
        a, a, (b"<title>Practice</title><h1>Practice</h1><p>Details.</p>"
               b'<a href="https://brand.example/contact">Contact</a>'), "text/html", 200, ()))
    state = client.get(f"{PREFIX}/geo-runs/run-1/target", headers=headers).json()
    assert state["pending_urls"] == [a]
    calls = len(reader.calls)
    second = client.post(f"{PREFIX}/geo-runs/run-1/target", headers=headers,
                         json={"name": NAME, "website": URL, "supporting_urls": [a]})
    assert second.status_code == 200
    assert second.json()["pending_urls"] == []
    assert len(reader.calls) == calls
    with store.connection() as con:
        rows = [json.loads(row["payload"]) for row in con.execute(
            "SELECT payload FROM brand_candidates WHERE project_id='case' ORDER BY rowid")]

    detail = client.get(f"{PREFIX}/geo-runs/run-1", headers=headers).json()

    assert detail["delivery"]["state"] == "ready_for_review"
    assert detail["delivery"]["report"]["target"]["supporting_urls"] == [URL, a]


def test_recovery_reaches_runs_after_a_long_waiting_prefix(project, monkeypatch):
    from geo_insight.agent.budgets import BudgetPolicy
    from geo_insight.web.geo_runs import collection_routes

    store, actor, questions = project
    _, snapshot = _seed(project)
    policy = BudgetPolicy(tasks=4, tools=4, run_seconds=300, task_seconds=60,
                          external_seconds=60, web_seconds=60, cost_limit_micros=0)
    policy_json = json.dumps(asdict(policy), sort_keys=True)
    scope = {"project_id": "case", "kind": "question_set", "object_id": "sampling", "revision": 1}
    with store.transaction() as con:
        for index in range(50):
            run_id = f"wait-{index:02d}"
            con.execute("INSERT INTO runs(project_id, run_id, snapshot, policy, policy_digest, overrun) "
                        "VALUES (?, ?, ?, ?, ?, 0)",
                        ("case", run_id, json.dumps(scope), policy_json,
                         sha256(policy_json.encode()).hexdigest()))
            con.execute("INSERT INTO collection_runs(project_id, run_id, plan, mode, state) "
                        "VALUES (?, ?, ?, ?, ?)",
                        ("case", run_id, json.dumps({"question_set": scope}), "browser_live", "complete"))
            con.execute("INSERT INTO collection_research(project_id, run_id, metric_id, delivery) "
                        "VALUES (?, ?, ?, ?)",
                        ("case", run_id, snapshot.object_id,
                         json.dumps({"state": "partial", "artifacts": [], "blocked": ["target_confirmation"]})))
        con.execute("INSERT INTO runs(project_id, run_id, snapshot, policy, policy_digest, overrun) "
                    "VALUES (?, ?, ?, ?, ?, 0)",
                    ("case", "run-live", json.dumps(scope), policy_json,
                     sha256(policy_json.encode()).hexdigest()))
        con.execute("INSERT INTO collection_runs(project_id, run_id, plan, mode, state) "
                    "VALUES (?, ?, ?, ?, ?)",
                    ("case", "run-live", json.dumps({"question_set": scope}), "browser_live", "running"))
        con.execute("INSERT INTO collection_slots(project_id, run_id, slot_id, position, state) "
                    "VALUES (?, ?, ?, ?, ?)", ("case", "run-live", "slot-live", 1, "pending"))
    dispatched = []

    async def fake(store_, actor_, run, **_kwargs):
        dispatched.append(run.object_id)

    module = implementation("web.geo_runs")
    monkeypatch.setattr(module, "continue_browser_research", fake)
    _router, recover = collection_routes(store, lambda: actor, lambda: actor)
    recover(actor)
    recover(actor)
    assert dispatched == ["run-live"]
    _router2, recover2 = collection_routes(store, lambda: actor, lambda: actor)
    recover2(actor)
    assert "run-live" in dispatched


def test_workbench_ui_shows_missing_page_and_finishes_retry(project):
    import socket
    import threading
    import time

    import uvicorn
    from playwright.sync_api import sync_playwright

    store, actor, _ = project
    imported, snapshot = _seed(project)
    with store.connection() as con:
        digest = con.execute("SELECT raw_digest FROM public_source_reads WHERE project_id='case' "
                             "AND requested_url=? ORDER BY rowid DESC LIMIT 1", (URL,)).fetchone()["raw_digest"]
    site = Ref(actor.project_id, "raw_evidence", digest, 1)
    missing = "https://brand.example/missing"
    CaseService(store).record_candidate(actor, BrandCandidate(
        NAME, (imported.object_id,), URL, "verified", (URL, missing), (site,), snapshot))
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    origin = f"http://127.0.0.1:{port}"
    app = create_app(WebSettings(store.path.parent, origin, "case", TOKEN), store)
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    try:
        for _ in range(50):
            if server.started:
                break
            time.sleep(0.1)
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch()
            try:
                page = browser.new_page()
                page.goto(origin)
                page.wait_for_load_state("networkidle")
                page.fill("#token", TOKEN)
                page.click("#login-form button")
                page.wait_for_selector("#workspace", state="visible")
                page.wait_for_selector("#snapshot option", state="attached")
                page.wait_for_function(
                    "() => [...document.querySelectorAll('#collection-existing option')].some((o) => o.value === 'run-1')")
                page.select_option("#collection-existing", "run-1")
                page.get_by_role("link", name="竞品与信源", exact=True).click()
                page.wait_for_selector("#collection-target", state="visible")
                page.wait_for_function(
                    "() => (document.getElementById('collection-target-status')?.textContent || '').includes('缺页待补')")
                assert page.is_visible("#collection-target-retry")
                record_public_snapshot(store, actor, PublicSnapshot(
                    missing, missing,
                    (b"<title>Practice</title><h1>Practice</h1><p>Family practice details.</p>"
                     b'<a href="https://brand.example/contact">Contact</a>'), "text/html", 200, ()))
                page.click("#collection-target-retry")
                page.wait_for_function(
                    "() => (document.getElementById('collection-target-status')?.textContent || '').includes('待审稿件已生成')",
                    timeout=20000)
                assert page.is_hidden("#collection-target-retry")
                assert page.is_hidden("#collection-target-form")
            finally:
                browser.close()
    finally:
        server.should_exit = True
        thread.join(timeout=5)


def test_partial_capture_failure_keeps_website_evidence_usable(project, monkeypatch):
    store, actor, _ = project
    _seed(project, site=True)
    module = implementation("web.geo_runs")

    class Reader:
        def fetch(self, *_args, **_kwargs):
            raise TimeoutError("team page timeout")

    monkeypatch.setattr(module, "PublicReader", lambda: Reader())
    client, headers = _client(store)
    response = client.post(f"{PREFIX}/geo-runs/run-1/target", headers=headers,
                           json={"name": NAME, "website": URL,
                                 "supporting_urls": ["https://brand.example/team"]})
    assert response.status_code == 200
    assert response.json()["capture_failures"] == {"https://brand.example/team": "timeout"}
    detail = client.get(f"{PREFIX}/geo-runs/run-1", headers=headers).json()
    assert detail["delivery"]["state"] == "ready_for_review"
    assert detail["delivery"]["report"]["target"]["supporting_urls"] == [URL]


def test_budget_exhaustion_is_reported_while_keeping_the_target(project, monkeypatch):
    from geo_insight.agent.budgets import BudgetExceeded

    store, actor, _ = project
    _seed(project, site=True)
    module = implementation("web.geo_runs")

    def denied(*_args, **_kwargs):
        raise BudgetExceeded("web_seconds")

    monkeypatch.setattr(module.RunService, "reserve", denied)
    client, headers = _client(store)
    response = client.post(f"{PREFIX}/geo-runs/run-1/target", headers=headers,
                           json={"name": NAME, "website": URL,
                                 "supporting_urls": ["https://brand.example/team"]})
    assert response.status_code == 200
    assert response.json()["capture_failures"] == {
        "https://brand.example/team": "budget_exhausted"}
    assert response.json()["pending_urls"] == ["https://brand.example/team"]
    state = client.get(f"{PREFIX}/geo-runs/run-1/target", headers=headers).json()
    assert state["target"]["name"] == NAME
    assert state["pending_urls"] == ["https://brand.example/team"]


def test_conflict_keeps_the_previous_ready_report(project):
    store, actor, _ = project
    _seed(project, site=True)
    client, headers = _client(store)
    first = client.post(f"{PREFIX}/geo-runs/run-1/target", headers=headers,
                        json={"name": NAME, "website": URL})
    assert first.status_code == 200
    same = client.post(f"{PREFIX}/geo-runs/run-1/target", headers=headers,
                       json={"name": NAME, "website": URL})
    assert same.status_code == 200 and same.json()["reused"] is True
    conflict = client.post(f"{PREFIX}/geo-runs/run-1/target", headers=headers,
                           json={"name": "另一个机构", "website": URL})
    assert conflict.status_code == 409
    detail = client.get(f"{PREFIX}/geo-runs/run-1", headers=headers).json()
    assert detail["delivery"]["state"] == "ready_for_review"
    assert detail["delivery"]["report"]["target"]["name"] == NAME
    assert client.get(f"{PREFIX}/geo-runs/run-1/delivery", headers=headers).status_code == 200
    state = client.get(f"{PREFIX}/geo-runs/run-1/target", headers=headers).json()
    assert state["target"]["name"] == NAME


def test_background_recovery_finishes_confirmed_partial_run(project):
    from geo_insight.web.geo_runs import collection_routes

    store, actor, _ = project
    _seed(project, site=True)
    client, headers = _client(store)
    assert client.post(f"{PREFIX}/geo-runs/run-1/target", headers=headers,
                       json={"name": NAME, "website": URL}).status_code == 200
    with store.transaction() as con:
        con.execute("UPDATE collection_research SET delivery=? WHERE project_id='case' AND run_id='run-1'",
                    (json.dumps({"state": "partial", "artifacts": [], "blocked": ["target_confirmation"],
                                 "strategies": [], "report": None}),))
        con.execute("UPDATE collection_runs SET last_outcome='complete' WHERE project_id='case' AND run_id='run-1'")
    before_observations = len(ObservationService(store).list(actor, "formal"))
    _router, recover = collection_routes(store, lambda: actor, lambda: actor)
    recover(actor)
    detail = client.get(f"{PREFIX}/geo-runs/run-1", headers=headers).json()
    assert detail["delivery"]["state"] == "ready_for_review"
    artifacts = detail["delivery"]["artifacts"]
    assert len(artifacts) == 2
    recover(actor)
    assert client.get(f"{PREFIX}/geo-runs/run-1", headers=headers).json()["delivery"]["artifacts"] == artifacts
    assert len(ObservationService(store).list(actor, "formal")) == before_observations


def test_candidate_rows_count_their_own_observation_members(project):
    store, actor, _ = project
    refs, _snapshot = _seed_multi(project, [
        ("甲机构是候选。", ("甲机构",), True),
        ("乙机构是候选。", ("乙机构",), False),
    ])
    client, headers = _client(store)
    state = client.get(f"{PREFIX}/geo-runs/run-1/target", headers=headers).json()
    by_name = {item["name"]: item for item in state["candidates"]}
    assert by_name["甲机构"]["mentions"] == 1
    assert by_name["甲机构"]["observation_ids"] == [refs[0].object_id]
    assert by_name["甲机构"]["state"] == "approved"
    assert by_name["甲机构"]["recommended_members"] == [refs[0].object_id]
    assert by_name["乙机构"]["mentions"] == 1
    assert by_name["乙机构"]["observation_ids"] == [refs[1].object_id]
    assert by_name["乙机构"]["state"] == "pending_review"


def test_other_project_cannot_read_or_confirm_the_run(project, tmp_path):
    store, actor, _ = project
    _seed(project)
    client, headers = _client(store)
    other = store.init_project("other")
    assert other.project_id == "other"
    response = client.get("/api/projects/other/geo-runs/run-1/target", headers=headers)
    assert response.status_code in {403, 404}
