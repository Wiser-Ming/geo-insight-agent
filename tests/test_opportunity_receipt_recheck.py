from dataclasses import asdict
import json

from geo_insight.casework.opportunity_recovery import recheck_recorded_sources
from test_opportunity import _study, _page
from test_imports import project


def test_recheck_uses_only_this_runs_archived_search_and_page_evidence(project, monkeypatch):
    name, url = '四川青和律师事务所', 'https://recheck.example/family'
    store, actor, run, snapshot, comparison = _study(project, [([name], []), ([], [])])
    monkeypatch.setattr('geo_insight.casework.opportunity_recovery.comparison_report', lambda *args: comparison)
    ref = _page(store, actor, url, name, '婚姻家事')
    research = {'run_id': run.object_id, 'snapshot': asdict(snapshot), 'mode': 'deepseek_live', 'gaps': [],
        'stop_reason': 'no_evidenced_opportunity', 'target_selection': {'research_round': 2,
            'research': {'events': [{'state': 'captured', 'ref': asdict(ref), 'url': url}]}}}
    with store.transaction() as con:
        con.execute('UPDATE collection_research SET result=? WHERE project_id=? AND run_id=?',
                    (json.dumps(research), actor.project_id, run.object_id))
    result = recheck_recorded_sources(store, actor, run, intent={'region': '成都', 'service_terms': ['婚姻家事']},
                                    topic='成都婚姻家事咨询', recorded_queries={f'{name} 成都 婚姻家事 官网': (url,)})
    assert result['target_selection']['target']['name'] == name
    assert result['target_selection']['research']['mode'] == 'same_run_recorded_sources'
    assert result['target_selection']['research']['web_reads_enabled'] is False
    repeated = recheck_recorded_sources(store, actor, run, intent={'region':'成都','service_terms':['婚姻家事']},
        topic='成都婚姻家事咨询',recorded_queries={f'{name} 成都 婚姻家事 官网':(url,)})
    assert repeated['target_selection']['target']['name'] == name
    assert repeated['source_recheck']['archive_evidence_ids'] == result['source_recheck']['archive_evidence_ids']
