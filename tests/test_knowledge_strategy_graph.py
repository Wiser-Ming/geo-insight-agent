from dataclasses import asdict
from types import SimpleNamespace

from geo_insight.agent.geo_strategy import Diagnoses, Strategies, Reviews, run_geo_strategy
from geo_insight.evidence.store import EvidenceStore
from test_opportunity import _study
from test_imports import project


def test_actual_subgraph_retrieves_originals_reviews_and_archives_business_mapping(project, monkeypatch):
    monkeypatch.setattr('geo_insight.delivery.channel_research.research_channels',
                        lambda *args, **kwargs: {'plans': [], 'events': [], 'status': 'not_part_of_this_controlled_case'})
    store, actor, run, snapshot, _ = _study(project, [(['青和事务所'], [])])
    calls = []
    class Knowledge:
        client = SimpleNamespace(timeout=180)
        version = 'version-one'
        def search_methods(self, query, **kwargs):
            calls.append(('search', query, self.client.timeout))
            return [{'knowledge_id': 'method-one', 'knowledge_type': 'method', 'title': '可读内容',
                     'source_refs': [{'source_id': 'P01', 'source_type': 'paper', 'chunk_id': 'chunk-one', 'quote': 'original quote'}],
                     'knowledge_base_version': self.version}]
        def get_source_evidence(self, key):
            calls.append(('original', key, self.client.timeout))
            return {'source_id': 'P01', 'content': 'The original quote is here.', 'knowledge_base_version': self.version}
    class Model:
        seed = '成都咨询服务'
        def structured(self, action, text, schema, **kwargs):
            if schema is Diagnoses:
                return schema.model_validate({'diagnoses': [{
                    'diagnosis_id': 'd1', 'problem_type': 'observation_gap', 'problem_description': '采样表现需要复测',
                    'business_evidence_ids': [snapshot.object_id],
                    'evidence_bindings': [{'evidence_id': snapshot.object_id, 'quote': '本次实际采样'}],
                    'confirmed_findings': ['本次实际采样'], 'optimization_hypotheses': ['需复测'],
                    'limitations': ['一次采样'], 'knowledge_query': '重复采样', 'domain': 'measurement'}]})
            if schema is Strategies:
                return schema.model_validate({'strategies': [{
                    'strategy_id': 's1', 'title': '完善服务说明', 'diagnosis_id': 'd1', 'business_objective': '明确咨询材料',
                    'business_evidence_ids': [snapshot.object_id], 'geo_method_ids': ['method-one'],
                    'applicability_explanation': '需在相同题目下复测', 'execution_target': 'new_content',
                    'execution_steps': ['核对事实', '编写材料'], 'responsible_role': '编辑',
                    'prerequisites': ['专业复核'], 'deliverables': ['稿件'], 'priority': 'high',
                    'acceptance_criteria': ['来源可回查'], 'risks': ['非因果证据']}], 'excluded_methods': []})
            assert schema is Reviews
            return schema.model_validate({'reviews': [{'strategy_id': 's1', 'passed': True, 'issues': [],
                'revision_actions': [], 'next_action': 'done', 'knowledge_query': None}]})
    analysis = {'snapshot': asdict(snapshot), 'target': None,
                'target_selection': {'selected_candidate': {'eligibility': {
                    'identity_supported': True, 'target_service_supported': True}, 'name': '青和事务所'}},
                'capture_pages': [], 'analysis': {'sample_groups': {}},
                'business_findings': {'findings': [{'statement': '本次实际采样'}], 'groups': []}}
    result = run_geo_strategy(store, actor, run, analysis, model=Model(), knowledge=Knowledge())
    assert result['status'] == 'ready_for_review'
    assert result['strategies'][0]['geo_method_ids'] == ['method-one']
    assert result['knowledge_queries'][0]['diagnosis_id'] == 'd1'
    assert calls[0][2] <= 5  # Actual frozen test tool budget, not the client's default 180s.
    assert b'method-one' in EvidenceStore(store).read_raw(actor, __import__('geo_insight.core.access', fromlist=['Ref']).Ref(**result['evidence_bundle']))
