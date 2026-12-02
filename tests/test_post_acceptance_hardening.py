import json
from dataclasses import replace
import pytest
from test_imports import project


def test_draft_repair_retains_the_original_user_edit_request():
    from geo_insight.delivery.live_content import generate_draft,Draft,DraftReview
    from geo_insight.delivery.artifacts import FactBinding
    from geo_insight.core.access import Ref
    request={'request_key':'fixed-request','requested_changes':'删去资历宣传，保留咨询问题清单'}
    class Model:
        seed='咨询准备';model_id='controlled';reviews=0
        def structured(self,action,text,schema,**kwargs):
            packet=json.loads(text.split('\n',1)[1])
            if schema is Draft:
                if self.reviews:
                    assert packet['local_revision']['requested_changes']==request['requested_changes']
                    assert packet['local_revision']['request_key']==request['request_key']
                return Draft(title='咨询准备指南',summary='整理咨询前应确认的问题。',
                    prose='## 咨询准备\n'+('请核实您希望获得的服务与已有资料。'*10),evidence_ids=['e1'],factual_sentences=[])
            self.reviews+=1
            return DraftReview(state='needs_revision' if self.reviews==1 else 'requires_professional_review',
                               issues=['需删除宣传语'] if self.reviews==1 else [])
    model=Model();fact=FactBinding('f','页面列明婚姻家庭',Ref('case','raw_evidence','source',1),'婚姻家庭')
    generate_draft(model,'content','key',(fact,),strategies=[],_revision=request)
    assert model.reviews==2


def test_heading_review_uses_delivered_fields_and_actually_reviews_h1():
    from geo_insight.delivery.live_content import generate_draft,Draft,DraftReview
    from geo_insight.delivery.artifacts import FactBinding
    from geo_insight.core.access import Ref
    discarded='这段新增正文不属于本次修改范围。'
    before={'title':['原有页面标题'],'meta_description':['原有页面描述'],'body':['原页介绍婚姻家庭。']}
    class Model:
        seed='补齐主标题';model_id='controlled'
        def structured(self,action,text,schema,**kwargs):
            if schema is Draft:
                return Draft(title='模型擅改的页面标题',summary='模型擅改的页面描述。',h1='婚姻家庭咨询准备',
                    prose='## 不应采用的新增内容\n'+discarded*10,evidence_ids=['e1'],factual_sentences=[discarded])
            packet=json.loads(text.split('\n',1)[1])
            assert packet['title']=='原有页面标题'
            assert packet['summary']=='原有页面描述'
            assert packet['draft']=='原页介绍婚姻家庭。'
            assert packet['h1']=='婚姻家庭咨询准备'
            assert packet['modified_fields']==['h1']
            assert discarded not in packet['declared_claims']
            return DraftReview(state='requires_professional_review',issues=[])
    fact=FactBinding('f','原页介绍婚姻家庭。',Ref('case','raw_evidence','source',1),'婚姻家庭')
    text=generate_draft(Model(),'website','key',(fact,),before=before,
        strategies=[{'strategy_id':'s','title':'补齐H1','execution_steps':['补充主标题','检查H1与页面主题一致'],'execution_target':'https://firm.example/'}])
    assert text.body==before['body'][0] and text.h1=='婚姻家庭咨询准备'
    assert text.structured_data['editorial_review']['declared_claims']==[]


def test_heading_only_draft_preserves_missing_meta_without_weakening_other_validation(project):
    from test_artifacts_reviews import fixture_case
    from geo_insight.delivery.live_content import preserve_website_fields
    a,_,service,_,actor,request,text,url=fixture_case(project)
    site=replace(request,key='heading',kind='website',page_url=url,page_before=request.facts[0].evidence)
    before=service._check_request(actor,site)
    draft=preserve_website_fields(replace(text,h1='咨询准备'),before,
        [{'strategy_id':'s','title':'补齐H1','execution_steps':['设置H1']}])
    assert draft.summary==''
    staged=service.stage_artifact(actor,site,draft)
    assert staged.text.summary=='' and staged.text.title=='Current title'
    with pytest.raises(ValueError):
        service.stage_artifact(actor,replace(site,key='wrong-body'),replace(draft,body='未经请求改写正文。'))
    with pytest.raises(ValueError):
        service.stage_artifact(actor,replace(request,key='missing-summary'),replace(text,summary=''))


def test_heading_only_patch_does_not_invent_a_missing_page_title():
    from geo_insight.delivery.live_content import preserve_website_fields
    from geo_insight.delivery.artifacts import DraftText
    draft=preserve_website_fields(DraftText('模型生成新Title','模型生成Meta','新正文',h1='咨询准备'),
        {'title':[],'meta_description':[],'body':['原页正文']},
        [{'strategy_id':'s','title':'补齐H1','execution_steps':['设置H1']}])
    assert draft.title=='' and draft.summary=='' and draft.body=='原页正文'


@pytest.mark.parametrize('meta_step',['更新Meta描述','将Meta描述改为新的咨询准备说明'])
def test_requested_meta_edit_is_not_silently_discarded_by_h1_preservation(meta_step):
    from geo_insight.delivery.live_content import preserve_website_fields
    from geo_insight.delivery.artifacts import DraftText
    draft=DraftText('原有标题','已按要求补充的页面描述','原页正文',h1='新主标题')
    result=preserve_website_fields(draft,{'title':['原有标题'],'meta_description':[],'body':['原页正文']},
        [{'strategy_id':'s','title':'补齐H1与Meta','execution_steps':['补齐H1',meta_step]}])
    assert result.summary=='已按要求补充的页面描述'
    assert result.structured_data.get('grounded_change',{}).get('modified_fields')!=['h1']


def test_editorial_review_accepts_a_valid_maximum_length_artifact_key():
    from geo_insight.delivery.live_content import editorial_review_identity
    from geo_insight.agent.budgets import AttemptRequest
    key='website-'+'x'*80
    identity=editorial_review_identity('website',key,'a'*10,'review input')
    AttemptRequest(identity,'live-model','deepseek-flash','model')
    assert identity!=editorial_review_identity('website',key+'y','a'*10,'review input')


def test_h1_link_proposal_is_explicitly_no_patch_and_cannot_hide_a_link_change(project):
    from geo_insight.agent.public_sources import record_public_snapshot
    from geo_insight.security.egress import PublicSnapshot
    from test_artifacts_reviews import fixture_case
    from geo_insight.delivery.live_content import preserve_website_fields
    _,_,service,_,actor,request,text,_=fixture_case(project)
    url='https://public.example/linked'
    raw=record_public_snapshot(service.store,actor,PublicSnapshot(url,url,
        b'<title>Current title</title><h1>Current heading</h1><p>Official source fact.</p><a href="https://public.example/contact?tracking=demo">Contact</a>',
        'text/html',200,()))
    site=replace(request,key='links',kind='website',page_url=url,page_before=raw)
    before=service._check_request(actor,site)
    draft=preserve_website_fields(replace(text,h1='New heading',internal_links=('https://public.example/new',)),before,
        [{'strategy_id':'s','title':'补齐H1','execution_steps':['补齐H1']}])
    assert draft.internal_links==()
    assert draft.structured_data['grounded_change']['internal_links_scope']=='unchanged_no_link_patch'
    service.stage_artifact(actor,site,draft)
    with pytest.raises(ValueError):
        service.stage_artifact(actor,replace(site,key='wrong-links'),replace(draft,internal_links=tuple(before['internal_links'])))


def test_website_review_receives_the_full_retained_excerpt(project,monkeypatch):
    from geo_insight.delivery import graph
    from test_delivery_revisions import _confirmed,URL
    store,actor,run,snapshot,_=_confirmed(project)
    analysis=graph.delivery_analysis(store,actor,snapshot,run.object_id,{'gaps':[]},'browser_live')
    page=next(p for p in analysis['capture_pages'] if p['role']=='verified_brand_website')
    page['fields']['body']=[f'保留原页片段{i}' for i in range(45)]
    analysis['grounded_strategies']=[{'strategy_id':'s','diagnosis_id':'d','execution_target':URL,
                                    'title':'补齐H1','execution_steps':['补齐H1']}]
    analysis['grounded_diagnoses']=[{'diagnosis_id':'d','problem_type':'website_content_gap'}]
    class Captured(Exception):pass
    def generate(model,kind,key,facts,**kwargs):
        assert kind=='website'
        assert kwargs['before']['body']==page['fields']['body']
        raise Captured()
    monkeypatch.setattr(graph,'generate_draft',generate)
    with pytest.raises(Captured): graph._build_drafts(store,actor,run.object_id,analysis,None,object())


def test_heading_context_uses_the_same_bounded_public_projection_as_collection(project):
    from geo_insight.agent.public_sources import record_public_snapshot
    from geo_insight.security.egress import PublicSnapshot
    from test_artifacts_reviews import fixture_case
    from geo_insight.delivery.live_content import preserve_website_fields
    _,_,service,_,actor,request,text,_=fixture_case(project)
    url='https://public.example/long'
    body='原页事实说明。'*180
    raw=record_public_snapshot(service.store,actor,PublicSnapshot(url,url,
        ('<title>Current title</title><h1>Current heading</h1><p>'+body+'</p>').encode(),
        'text/html',200,()))
    site=replace(request,key='long',kind='website',page_url=url,page_before=raw)
    before=service._check_request(actor,site)
    # The research projection is bounded per paragraph; the original stays archived.
    projected={**before,'body':tuple(p[:600] for p in before['body'])}
    draft=preserve_website_fields(replace(text,h1='New heading'),projected,
        [{'strategy_id':'s','title':'补齐H1','execution_steps':['补齐H1']}])
    service.stage_artifact(actor,site,draft)
    assert len(draft.body)==600


@pytest.mark.parametrize('keep_step',['不更新Meta描述','不要 修改正文','无需调整页面描述和站内链接'])
def test_explicit_non_editing_instructions_do_not_disable_h1_preservation(keep_step):
    from geo_insight.delivery.live_content import preserve_website_fields
    from geo_insight.delivery.artifacts import DraftText
    draft=DraftText('不应使用的新标题','不应使用的新描述','不应使用的新正文',h1='新主标题')
    result=preserve_website_fields(draft,{'title':['原有标题'],'meta_description':['原有描述'],'body':['原页正文']},
        [{'strategy_id':'s','title':'补齐H1','execution_steps':['补齐H1',keep_step]}])
    assert result.body=='原页正文' and result.summary=='原有描述'
