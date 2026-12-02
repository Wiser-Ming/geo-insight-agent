from dataclasses import asdict
from types import SimpleNamespace
from geo_insight.agent.geo_strategy import Diagnoses, Strategies, Reviews, run_geo_strategy
from test_opportunity import _study, _page
from test_imports import project


def test_verified_content_opportunity_can_be_reviewed_without_a_previous_website_strategy(project,monkeypatch):
    monkeypatch.setattr('geo_insight.delivery.channel_research.research_channels',lambda *a,**k:{'plans':[]})
    store,actor,run,snapshot,_=_study(project,[(['青禾事务所'],[])])
    ref=_page(store,actor,'https://firm.example/','青禾事务所','婚姻家事')
    method={'knowledge_id':'helpful-original','title':'Helpful content','source_refs':[{'source_id':'G03','source_type':'official_guide','chunk_id':'chunk-1','quote':'helpful original'}],'knowledge_base_version':'v1'}
    class Knowledge:
        client=SimpleNamespace(timeout=55);version='v1'
        def search_methods(self,*a,**k):return []
        def search_documents(self,*a,**k):return [method.copy()]
        def get_source_evidence(self,*a,**k):return {'source_id':'G03','content':'helpful original','knowledge_base_version':'v1'}
    class Model:
        seed='咨询准备'
        strategies=0
        def structured(self,action,text,schema,**kwargs):
            if schema is Diagnoses:return schema(diagnoses=[])
            if schema is Strategies:
                self.strategies+=1
                if self.strategies==1:return schema(strategies=[],excluded_methods=[])
                return schema.model_validate({'strategies':[{'strategy_id':'content-opportunity','title':'咨询准备指南','diagnosis_id':'sampled-content-opportunity','business_objective':'回应实际问题','business_evidence_ids':[snapshot.object_id,ref.object_id],'geo_method_ids':['helpful-original'],'applicability_explanation':'Google内容编辑参考，不是豆包内部规则','execution_target':'new_content','execution_steps':['核对业务资料','撰写完整咨询准备文章'],'responsible_role':'编辑与专业审核人','prerequisites':['核对事实和权限'],'deliverables':['完整文章'],'priority':'P1','acceptance_criteria':['逐项证据可回查'],'risks':['未经实施复测']}],'excluded_methods':[]})
            assert schema is Reviews
            return schema.model_validate({'reviews':[{'strategy_id':'content-opportunity','passed':True,'issues':[],'revision_actions':[],'next_action':'done','knowledge_query':None}]})
    analysis={'snapshot':asdict(snapshot),'target':None,'target_selection':{'selected_candidate':{'name':'青禾事务所','eligibility':{'identity_supported':True,'target_service_supported':True},'public_evidence':[{'ref':asdict(ref),'url':'https://firm.example/','service_excerpt':'婚姻家事服务','identity_excerpt':'青禾事务所','region_excerpt':'成都'}]}},'capture_pages':[],'analysis':{'sample_groups':{}},'business_findings':{'findings':[],'groups':[{'question_id':'Q2','prompt':'咨询前怎样准备资料？','kind':'knowledge'}]}}
    value=run_geo_strategy(store,actor,run,analysis,model=Model(),knowledge=Knowledge())
    assert [s['strategy_id'] for s in value['strategies']]==['content-opportunity']
