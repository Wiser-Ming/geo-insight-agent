from copy import deepcopy
import pytest
from test_imports import project


def test_local_revision_replaces_only_requested_artifact_and_clears_stale_approval():
    from geo_insight.delivery.local_revision import apply_local_draft
    article={'kind':'content','ref':{'object_id':'article','revision':1},'state':'approved',
        'proposed':{'title':'旧稿','body':'旧正文','structured_data':{}},'evidence':[]}
    website={'kind':'website','ref':{'object_id':'website','revision':1},'state':'pending_review'}
    status={'sampling':'complete','professional_review':'approved',
            'verification':{'professional_conclusion':'approved','fact_support':'supported','literal_anchor':'verified','fact_counts':{'supported':1}},
            'state_meaning':'approved_for_publication'}
    original={'artifacts':[article,website],'status':status,'report':{
        'artifacts':[article,website],'status':deepcopy(status),'release_state':'ready_for_publication',
        'claim_status':[{'artifact':article['ref'],'fact_state':'supported'}],
        'business_delivery':{'actions':[{'title':'保留策略'}],'drafts':[{'ref':article['ref'],'body':'旧正文'}],
                             'website_changes':[website]}}}
    revised={**deepcopy(article),'ref':{'object_id':'article','revision':2},'state':'pending_review',
             'proposed':{'title':'新稿','body':'新正文','structured_data':{'editorial_review':{'state':'needs_revision','issues':['待核']}}}}
    result=apply_local_draft(original,revised)
    assert original['artifacts'][0]['state']=='approved'
    assert result['artifacts'][1]==website
    assert result['report']['business_delivery']['actions']==original['report']['business_delivery']['actions']
    assert result['report']['business_delivery']['drafts'][0]['body']=='新正文'
    assert result['report']['business_delivery']['drafts'][0]['state']=='needs_revision'
    assert result['report']['status']['professional_review']=='pending_review'
    assert result['report']['release_state']=='pending_professional_review'
    assert result['report']['claim_status']==[]
    for actual in (result['status'],result['report']['status']):
        assert actual['verification']['professional_conclusion']=='pending_review'
        assert actual['verification']['fact_support']=='unknown'
        assert actual['verification']['fact_counts']=={}
        assert actual['verification']['literal_anchor']=='unknown'
        assert actual['state_meaning']=='draft_download_and_review'
    with pytest.raises(ValueError): apply_local_draft(original,{**revised,'kind':'unrelated'})

    with_claim={**revised,'claims':[{'claim_id':'new','structural_ok':True,'semantic_state':'supported',
        'assessor':'controlled','evidence':{'kind':'raw_evidence'}}],
        'evidence':[{'fact_id':'new','statement':'正文实际声明'}]}
    updated=apply_local_draft(original,with_claim)
    assert updated['report']['claim_status'][0]['statement']=='正文实际声明'
    assert updated['status']['verification']['fact_counts']=={'supported':1}


def test_local_revision_stores_new_report_and_preserves_other_artifact(project,monkeypatch):
    import json
    from types import SimpleNamespace
    from geo_insight.delivery.local_revision import LocalDraftRevisionService
    from geo_insight.delivery.report_revisions import DeliveryRevisionService,DeliveryRevisionConflict
    from geo_insight.delivery.artifacts import DraftText
    from geo_insight.collection.scheduler import CollectionService
    from test_delivery_revisions import _confirmed
    store,actor,run,_,_=_confirmed(project)
    original=DeliveryRevisionService(store).refresh(actor,run)
    strategies=[{'strategy_id':'content-test','execution_target':'new_content'}]
    workflow={'strategies':strategies,'review':[{'strategy_id':'content-test','passed':True}]}
    original['report']['business_delivery']['knowledge_workflow']=workflow
    with store.transaction() as c:
        c.execute('UPDATE collection_research SET delivery=? WHERE project_id=? AND run_id=?',
                  (json.dumps(original),actor.project_id,run.object_id))
    def generate(*args,**kwargs):
        assert kwargs['strategies']==strategies
        assert kwargs['_revision']['requested_changes']=='保留事实，增加咨询前的问题清单'
        return DraftText('调整后的咨询指南','咨询前的材料与问题准备说明。','## 先整理问题\n'+('请整理需要向律师核实的问题。'*12),
            structured_data={'grounded_change':{'strategy_ids':['content-test']},
                             'editorial_review':{'state':'requires_professional_review','issues':[]}})
    monkeypatch.setattr('geo_insight.delivery.local_revision.LiveModel.configured',
        lambda:SimpleNamespace(session=lambda *args:SimpleNamespace()))
    monkeypatch.setattr('geo_insight.delivery.local_revision.generate_draft',generate)
    service=LocalDraftRevisionService(store)
    result=service.revise(actor,run,kind='content',expected_revision=original['revision'],
        instruction='保留事实，增加咨询前的问题清单',request_key='fixed-test-request')
    assert result['revision']==original['revision']+1
    assert result['report']['business_delivery']['actions']==original['report']['business_delivery']['actions']
    assert [a for a in result['artifacts'] if a['kind']=='website']==[a for a in original['artifacts'] if a['kind']=='website']
    assert result['artifacts'][0]['ref']['revision']>original['artifacts'][0]['ref']['revision']
    assert CollectionService(store).status(actor,run)['delivery']['revision']==result['revision']
    with pytest.raises(DeliveryRevisionConflict):
        service.revise(actor,run,kind='content',expected_revision=original['revision'],
            instruction='保留事实，增加咨询前的问题清单',request_key='fixed-test-request')


def test_local_revision_endpoint_requires_operator_and_a_valid_scoped_request(project,monkeypatch):
    from test_web_delivery_flow import _client
    from test_web_case import PREFIX
    store,actor,_=project
    client,headers=_client(store)
    calls=[]
    def revise(self,received_actor,run,**kwargs):
        calls.append((received_actor.project_id,run.object_id,kwargs))
        return {'revision':3}
    monkeypatch.setattr('geo_insight.delivery.local_revision.LocalDraftRevisionService.revise',revise)
    route=f'{PREFIX}/geo-runs/test-run/draft-revision'
    data={'kind':'content','expected_revision':2,'instruction':'删去未核验资历宣传','request_key':'test-request'}
    assert client.post(route,json=data).status_code==403
    assert client.post(route,json={**data,'kind':'whole_run'},headers=headers).status_code==422
    assert client.post(route,json=data,headers=headers).json()=={'revision':3}
    assert calls==[(actor.project_id,'test-run',data)]


@pytest.mark.parametrize('change_before_generation',[False,True])
def test_local_revision_cannot_publish_old_channel_content_under_new_binding(project,monkeypatch,change_before_generation):
    import json
    from types import SimpleNamespace
    from geo_insight.delivery.local_revision import LocalDraftRevisionService
    from geo_insight.delivery.report_revisions import DeliveryRevisionService,DeliveryRevisionConflict
    from geo_insight.delivery.artifacts import DraftText
    from geo_insight.delivery.channel_registry import ChannelRegistry
    from geo_insight.delivery.channels import ChannelAssessmentInput,ChannelCheck
    from geo_insight.collection.scheduler import CollectionService
    from test_delivery_revisions import _confirmed,_register,URL
    store,actor,run,snapshot,target=_confirmed(project)
    _register(store,actor,target,snapshot)
    original=DeliveryRevisionService(store).refresh(actor,run)
    original['report']['business_delivery']['knowledge_workflow']={
        'strategies':[{'strategy_id':'s','execution_target':'new_content'}],
        'review':[{'strategy_id':'s','passed':True}]}
    with store.transaction() as c:
        c.execute('UPDATE collection_research SET delivery=? WHERE project_id=? AND run_id=?',
                  (json.dumps(original),actor.project_id,run.object_id))
    def deny():
        ChannelRegistry(store).record_for_target(actor,ChannelAssessmentInput('official-website',URL,False,
            {'owner_authorization':ChannelCheck('denied')},None,('确认停止发布',)),
            target=target,snapshot=snapshot,channel_kind='own_channel')
    def generate(*args,**kwargs):
        if change_before_generation: pytest.fail('A known stale channel must be rejected before model generation')
        deny()
        return DraftText('调整后的咨询指南','咨询前的准备与核实建议。','## 准备问题\n'+('向律师核实服务范围。'*14),
                         structured_data={'grounded_change':{'strategy_ids':['s']}})
    if change_before_generation: deny()
    monkeypatch.setattr('geo_insight.delivery.local_revision.LiveModel.configured',
        lambda:SimpleNamespace(session=lambda *args:SimpleNamespace()))
    monkeypatch.setattr('geo_insight.delivery.local_revision.generate_draft',generate)
    with pytest.raises(DeliveryRevisionConflict):
        LocalDraftRevisionService(store).revise(actor,run,kind='content',expected_revision=original['revision'],
            instruction='仅修改此文章，不修改渠道',request_key='channel-race-test')
    assert CollectionService(store).status(actor,run)['delivery']['revision']==original['revision']
