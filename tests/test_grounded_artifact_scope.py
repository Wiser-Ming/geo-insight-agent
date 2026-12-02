from geo_insight.delivery.graph import grounded_website_source
import pytest
from test_imports import project


def test_content_only_strategy_does_not_trigger_website_rewrite():
    analysis = {'grounded_strategies': [{'strategy_id': 's1', 'execution_target': 'new_content', 'diagnosis_id': 'd1'}],
                'grounded_diagnoses': [{'diagnosis_id': 'd1', 'problem_type': 'observation_gap'}],
                'capture_pages': [{'url': 'https://firm.example/', 'role': 'verified_brand_website'}]}
    assert grounded_website_source(analysis) is None


def test_completed_article_survives_a_website_generation_failure(project, monkeypatch):
    import json
    from dataclasses import asdict
    from types import SimpleNamespace
    from geo_insight.delivery import graph
    from geo_insight.delivery.artifacts import ArtifactRequest, DraftText, FactBinding
    from geo_insight.evidence.store import EvidenceStore, RawDocument
    from geo_insight.knowledge.claims import SemanticCheck
    from test_delivery_revisions import _confirmed
    store, actor, run, snapshot, target = _confirmed(project)
    analysis = graph.delivery_analysis(store, actor, snapshot, run.object_id, {'gaps': []}, 'browser_live')
    source = analysis['capture_pages'][0]
    from geo_insight.core.access import Ref
    fact = FactBinding('f1', '提供婚姻家事法律咨询与资料准备说明。', Ref(**source['evidence']), '提供婚姻家事法律咨询与资料准备说明。')
    request = ArtifactRequest(run.object_id, 'content', Ref(**analysis['diagnosis']), (fact,))
    completed = DraftText('已完成的咨询材料文章', '文章摘要', '这是已经完成并应当保存的正文。')
    bundle = EvidenceStore(store).put_raw(actor, RawDocument(b'{}', 'application/json'))
    grounded = {'strategies': [{'strategy_id': 's1', 'diagnosis_id': 'd1', 'title': '解释服务',
        'business_evidence_ids': [snapshot.object_id], 'geo_method_ids': ['m1'],
        'execution_target': 'new_content', 'execution_steps': ['核对', '写稿'], 'responsible_role': '编辑',
        'acceptance_criteria': ['来源可核对'], 'prerequisites': [], 'deliverables': ['文章'],
        'priority': 'high', 'applicability_explanation': '有实际证据'}],
        'evidence_bundle': asdict(bundle), 'knowledge_base_version': 'v1', 'diagnoses': [], 'status': 'ready_for_review'}
    monkeypatch.setattr('geo_insight.agent.geo_strategy.run_geo_strategy', lambda *args, **kwargs: grounded)
    def failed_website(*args, **kwargs):
        raise graph.PartialGroundedDrafts([(request, completed)], 'controlled-scope')
    monkeypatch.setattr(graph, '_build_drafts', failed_website)
    result = graph.build_delivery_graph(store, actor, live_model=SimpleNamespace(
        run=run, intent={'knowledge_workflow': 1}, model_id='controlled'),
        assessor=lambda claim: SemanticCheck('supported', '逐字匹配', 'controlled')).invoke({
        'delivery_key': run.object_id, 'scope': asdict(snapshot), 'provenance': 'browser_live',
        'research': {'gaps': []}, 'assessed_at': '2026-12-02T00:00:00+00:00'})['result']
    assert [item['kind'] for item in result['artifacts']] == ['content']
    assert 'grounded_website_generation_incomplete' in result['blocked']


def test_website_rewrite_uses_exact_page_and_a_website_diagnosis():
    source = {'url': 'https://firm.example/service', 'role': 'verified_brand_website'}
    analysis = {'grounded_strategies': [{'strategy_id': 's1', 'execution_target': source['url'], 'diagnosis_id': 'd1'}],
                'grounded_diagnoses': [{'diagnosis_id': 'd1', 'problem_type': 'website_content_gap'}],
                'capture_pages': [{'url': 'https://firm.example/', 'role': 'verified_brand_website'}, source]}
    assert grounded_website_source(analysis) == source
    analysis['grounded_diagnoses'][0]['problem_type'] = 'observation_gap'
    assert grounded_website_source(analysis) is None
