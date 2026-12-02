from dataclasses import asdict
import json

from geo_insight.agent.budgets import BudgetPolicy
from geo_insight.agent.public_sources import record_public_snapshot
from geo_insight.agent.run_store import RunService
from geo_insight.analytics.metrics import MetricQuery, MetricService
from geo_insight.observations.imports import ImportBatch, ImportRecord, ObservationService
from geo_insight.security.egress import PublicSnapshot
from test_imports import make_obs, project, raw


def _study(project, samples):
    store, actor, questions = project
    records = []
    for index, (entities, _urls) in enumerate(samples):
        capture = make_obs(str(index), answer="、".join(entities) or "请进一步核实。")
        records.append(ImportRecord(raw({**capture, "source_type": "consumer_web"})))
    observations = ObservationService(store).import_batch(
        actor, ImportBatch("selection", questions, "formal", tuple(records)),
    ).observations
    runs = RunService(store)
    run = runs.create_run(actor, questions, BudgetPolicy())
    with store.transaction() as con:
        con.execute("INSERT INTO collection_runs(project_id, run_id, plan, mode, state) VALUES (?, ?, ?, ?, ?)",
                    (actor.project_id, run.object_id, json.dumps({"question_set": asdict(questions)}), "browser_live", "complete"))
        for index, observation in enumerate(observations, start=1):
            con.execute("INSERT INTO collection_slots(project_id, run_id, slot_id, position, state, intent_at, observation_id) "
                        "VALUES (?, ?, ?, ?, ?, ?, ?)", (actor.project_id, run.object_id, f"slot-{index}", index,
                                                        "imported", "2026-11-28T00:00:00+08:00", observation.object_id))
    snapshot = MetricService(store).compute_metrics(actor, MetricQuery(
        questions, "formal", "快速", collection_run_id=run.object_id, source_type="consumer_web",
    )).ref
    with store.transaction() as con:
        con.execute("INSERT INTO collection_research(project_id, run_id, metric_id) VALUES (?, ?, ?)",
                    (actor.project_id, run.object_id, snapshot.object_id))
    analysis = {"snapshot": asdict(snapshot), "observations": [
        {"observation_id": ref.object_id, "group": "recommendation", "intent": str(index),
         "extraction_state": "approved", "extraction_coverage": "complete",
         "entities": [{"name": name, "kind": "firm", "entity_key": name,
                       "stance": "recommended", "anchor_matches_original": True} for name in entities],
         "panel": [{"url": url, "title": title} for url, title in urls], "inline": []}
        for index, (ref, (entities, urls)) in enumerate(zip(observations, samples))
    ]}
    return store, actor, run, snapshot, analysis


def _page(store, actor, url, name, service, *, company=True):
    title = name if company else f"本地资讯 · {name}介绍"
    ownership = f"<footer>版权所有：{name}</footer>" if company else ""
    source = f"<title>{title}</title><h1>{service}</h1><p>成都·{name}提供{service}。</p>{ownership}"
    return record_public_snapshot(store, actor, PublicSnapshot(url, url, source.encode(), "text/html", 200, ()))


def test_business_service_heading_and_exact_provincial_copyright_alias_are_supported(project):
    from geo_insight.casework.opportunity import select_opportunity
    name, url = '四川青和律师事务所', 'https://qinghe.example/family'
    scope = _study(project, [([name], [(url, name)]), ([], [])])
    store, actor, *_ = scope
    page = f'<title>婚姻家庭-{name}</title><h2>婚姻家庭</h2>' + '<span>导航</span>' * 120 + '<p>成都咨询服务</p><footer>青和律师事务所版权所有</footer>'
    record_public_snapshot(store, actor, PublicSnapshot(url, url, page.encode(), 'text/html', 200, ()))
    result = select_opportunity(*scope, topic='成都离婚律师推荐', region='成都', service_terms=('婚姻家庭律师',))
    assert result['candidates'][0]['eligibility']['target_service_supported'] is True
    assert result['target']['name'] == name


def test_exact_full_name_and_observed_legal_suffix_abbreviation_share_one_candidate():
    from geo_insight.casework.opportunity import _rank_candidates
    rows = [{'observation_id': str(i), 'group': 'recommendation', 'intent': '选择',
             'extraction_state': 'pending_review', 'extraction_coverage': 'partial',
             'entities': [{'name': name, 'kind': 'firm', 'stance': 'mention', 'anchor_matches_original': True}]}
            for i, name in enumerate(['北京家理（成都）', '北京家理（成都）律师事务所'])]
    result, _ = _rank_candidates({'observations': rows}, {'0', '1'}, None)
    assert len(result) == 1
    assert result[0]['observed_n'] == 2


def test_partial_visibility_wins_against_frequent_relevant_company_and_unverified_business(project):
    from geo_insight.casework.opportunity import select_opportunity

    target = "川城青和事务所"
    leader = "川城和盛事务所"
    irrelevant = "川城广告机构"
    target_url = "https://opportunity.example/service"
    leader_url = "https://leader.example/service"
    fake_url = "https://news.example/intro"
    scope = _study(project, [
        ([target, leader, irrelevant], [(target_url, target), (leader_url, leader), (fake_url, irrelevant)]),
        ([leader], [(leader_url, leader)]),
        ([leader], [(leader_url, leader)]),
    ])
    store, actor, *_ = scope
    exact = _page(store, actor, target_url, target, "婚姻家事咨询")
    _page(store, actor, leader_url, leader, "婚姻家事咨询")
    _page(store, actor, fake_url, irrelevant, "婚姻家事咨询", company=False)
    output = select_opportunity(*scope, topic="成都婚姻家事咨询", region="成都", service_terms=("婚姻家事",))
    assert output["target"]["name"] == target
    assert output["target"]["site_evidence"] == [asdict(exact)]
    assert output["selected_candidate"]["visibility"]["mention_n"] == 1
    assert output["selected_candidate"]["visibility"]["recommendation_n"] == 1
    assert output["competitors"][0]["name"] == leader
    rejected = next(row for row in output["candidates"] if row["name"] == irrelevant)
    assert rejected["eligible"] is False
    assert rejected["visibility"]["mention_n"] == 1
    assert rejected["dimensions"]["business_fit"] is None


def test_explicit_zero_visibility_with_regulator_proof_stays_conditional_without_website(project):
    from geo_insight.casework.opportunity import select_opportunity

    name = "潮木家事事务所"
    registry = "https://directory.example.gov.cn/official"
    scope = _study(project, [([], [(registry, name)])])
    store, actor, *_ = scope
    _page(store, actor, registry, name, "婚姻家事咨询", company=False)
    output = select_opportunity(*scope, topic="成都婚姻家事咨询", region="成都", service_terms=("婚姻家事",),
                                specified_brand=name)
    assert output["mode"] == "specified_brand"
    assert output["selected_candidate"]["visibility"]["mention_n"] == 0
    assert output["selected_candidate"]["public_evidence"][0]["url"] == registry
    assert output["target"] is None
    assert output["stop_reason"] == "verified_business_website_unconfirmed"


def test_citation_first_and_only_authorized_bounded_fallback_reads(project):
    from geo_insight.casework.opportunity import OpportunityPolicy, select_opportunity

    name = "潮木家事事务所"
    directory = "https://index.example/guide"
    service = "https://service.example/department"
    scope = _study(project, [([name], [(directory, name), ("http://127.0.0.1/internal", name)])])
    calls = []

    class Reader:
        def fetch(self, url, hosts, seconds):
            calls.append(("read", url, hosts))
            content = (f"<title>{name}</title><h1>婚姻家事咨询</h1><p>成都专业服务</p><footer>版权所有：{name}</footer>"
                       if url == service else "<title>资讯</title><p>它是网站目录。</p>")
            return PublicSnapshot(url, url, content.encode(), "text/html", 200, ())

    def search(query):
        calls.append(("search", query, set()))
        return (service,)

    result = select_opportunity(*scope, topic="成都婚姻家事咨询", region="成都", service_terms=("婚姻家事",),
                                specified_brand=name, search=search, reader=Reader(),
                                policy=OpportunityPolicy(max_page_reads=2))
    assert result["target"]["website"] == service
    assert [(action, url) for action, url, _hosts in calls] == [
        ("read", directory), ("search", f"{name} 成都 婚姻家事 官网"), ("read", service),
    ]
    assert calls[2][2] == {"service.example", "www.service.example"}
