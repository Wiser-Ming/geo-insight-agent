from geo_insight.agent.content_opportunity import merge_knowledge
from test_imports import project
from test_opportunity import _study, _page


def test_search_can_inspect_official_result_after_unrelated_observation_links(project):
    from geo_insight.casework.opportunity import select_opportunity
    name = '青禾律师事务所'
    scope = _study(project, [([name], [(f'https://noise{i}.example/news', '法律资讯') for i in range(3)]), ([], [])])
    store, actor, *_ = scope
    for i in range(3):
        _page(store, actor, f'https://noise{i}.example/news', name, '婚姻家事', company=False)
    _page(store, actor, 'https://qinghe.example/family', name, '婚姻家事')
    result = select_opportunity(*scope, topic='成都离婚律师推荐', region='成都', service_terms=('婚姻家事',),
        search=lambda query: ('https://noise2.example/news', 'https://qinghe.example/family'))
    assert result['target'] and result['target']['website'] == 'https://qinghe.example/family'


def test_partial_strategy_revision_keeps_passed_strategy_and_its_review():
    from geo_insight.agent.content_opportunity import preserve_approved
    state = {'strategies': [{'strategy_id': 'pass'}, {'strategy_id': 'bad'}],
             'review': [{'strategy_id': 'pass', 'passed': True}, {'strategy_id': 'bad', 'passed': False}]}
    values, reviews = preserve_approved(state, [{'strategy_id': 'revised'}])
    assert [s['strategy_id'] for s in values] == ['pass', 'revised']
    assert reviews == [{'strategy_id': 'pass', 'passed': True}]


def test_owned_channel_is_conditional_and_bound_to_real_page_not_publishing_permission():
    from geo_insight.delivery.channel_research import owned_channel_plans
    strategies = [{'strategy_id': 's1', 'geo_method_ids': ['m1'], 'execution_target': 'new_content',
                   'title': '咨询准备文章'}]
    business = {'raw-one': {'kind': 'website', 'url': 'https://firm.example/family', 'text': '青禾律师事务所婚姻家事服务'}}
    plans = owned_channel_plans(strategies, business)
    assert plans[0]['public_entry'] == 'https://firm.example/family'
    assert plans[0]['state'] == 'pending' and plans[0]['channel_role'] == 'own_channel'
    assert plans[0]['publishing_permission'] == 'requires_owner_confirmation'
    assert plans[0]['evidence']['object_id'] == 'raw-one'
    assert owned_channel_plans(strategies, {'x': {'kind': 'observation', 'text': '官网据说存在'}}) == []


def test_heading_only_website_change_preserves_existing_reader_copy():
    from geo_insight.delivery.live_content import preserve_website_fields
    from geo_insight.delivery.artifacts import DraftText
    before = {'title': ['真实服务页'], 'meta_description': ['原服务描述'], 'body': ['原有服务事实。', '原有案例说明。']}
    text = DraftText('擅改Title', '改稿实施说明', '## 实施前提\n请先确认后台权限', h1='婚姻家事服务')
    strategies = [{'execution_steps': ['在案例列表前补充唯一H1', '检查H1主题与Title一致'],
                   'title': '补齐H1', 'strategy_id': 's1'}]
    result = preserve_website_fields(text, before, strategies)
    assert result.title == '真实服务页' and result.summary == '原服务描述'
    assert result.body == '原有服务事实。\n\n原有案例说明。'
    assert result.structured_data['grounded_change']['modified_fields'] == ['h1']


def test_verified_mobile_and_web_subdomains_do_not_create_a_false_identity_conflict(project):
    from geo_insight.casework.opportunity import select_opportunity
    from geo_insight.agent.public_sources import record_public_snapshot
    from geo_insight.security.egress import PublicSnapshot
    name='青禾律师事务所'
    urls=['https://m.qinghe.example/family','https://w.qinghe.example/family']
    scope=_study(project,[([name],[(url,name) for url in urls]),([],[])])
    store,actor,*_=scope
    for url in urls:
        body=f'<title>{name}</title><p>成都婚姻家事咨询</p><p>{url}</p><footer>{name}版权所有</footer>'
        record_public_snapshot(store,actor,PublicSnapshot(url,url,body.encode(),'text/html',200,()))
    value=select_opportunity(*scope,topic='成都离婚律师推荐',region='成都',service_terms=('婚姻家事',))
    assert value['target'] and not value['selected_candidate']['eligibility']['site_identity_conflict']


def test_linked_homepage_can_establish_ownership_for_an_observed_service_article(project):
    from geo_insight.casework.opportunity import select_opportunity
    from geo_insight.agent.public_sources import record_public_snapshot
    from geo_insight.security.egress import PublicSnapshot
    name='青禾律师事务所';url='https://qinghe.example/family'
    scope=_study(project,[([name],[(url,name)]),([],[])])
    store,actor,*_=scope
    article=f'<title>婚姻家事-{name}</title><p>成都婚姻家事服务</p><a href="https://qinghe.example/">首页</a>'
    record_public_snapshot(store,actor,PublicSnapshot(url,url,article.encode(),'text/html',200,()))
    _page(store,actor,'https://qinghe.example/',name,'婚姻家事')
    value=select_opportunity(*scope,topic='成都离婚律师推荐',region='成都',service_terms=('婚姻家事',))
    assert value['target'] and value['selected_candidate']['eligibility']['identity_supported']


def test_verified_partial_candidate_can_be_investigated_without_inventing_a_technical_gap(project):
    from geo_insight.casework.opportunity import select_opportunity
    from geo_insight.agent.public_sources import record_public_snapshot
    from geo_insight.security.egress import PublicSnapshot
    name='青禾律师事务所';url='https://qinghe.example/family'
    scope=_study(project,[([name],[(url,name)]),([],[])])
    store,actor,run,snapshot,analysis=scope
    for row in analysis['observations']: row['extraction_state']='pending_review'
    body=f'<title>{name}</title><meta name="description" content="服务介绍"><h1>婚姻家事</h1><p>成都婚姻家事服务</p><footer>{name}版权所有</footer>'
    record_public_snapshot(store,actor,PublicSnapshot(url,url,body.encode(),'text/html',200,()))
    value=select_opportunity(*scope,topic='成都离婚律师推荐',region='成都',service_terms=('婚姻家事',))
    assert value['target']
    assert value['selected_candidate']['dimensions']['visibility_gap'] is None
    assert value['selected_candidate']['technical_opportunities'] == []
    assert '待复核' in ' '.join(value['selected_candidate']['potential_opportunities'])


def test_reader_article_facts_exclude_internal_sampling_metadata():
    from geo_insight.delivery.live_content import reader_article_facts
    from geo_insight.delivery.artifacts import FactBinding
    from geo_insight.core.access import Ref
    site=Ref('case','raw_evidence','site',1);observation=Ref('case','raw_evidence','observation',1)
    facts=(FactBinding('sample','内部COL编号与冻结问题',observation,'原问答'),
           FactBinding('site','官网列明婚姻家庭',site,'婚姻家庭'))
    assert reader_article_facts(facts,site)==(facts[1],)


def test_draft_uses_short_scoped_evidence_aliases_and_keeps_real_ids_in_lineage():
    import json
    from geo_insight.delivery.live_content import generate_draft,Draft,DraftReview
    from geo_insight.delivery.artifacts import FactBinding
    from geo_insight.core.access import Ref
    raw_id='a'*64
    class Model:
        seed='咨询准备';model_id='controlled'
        def structured(self,action,text,schema,**kwargs):
            if schema is Draft:
                assert kwargs['evidence_ids']==frozenset({'e1'})
                assert raw_id not in text
                return schema(title='咨询准备指南',summary='关于准备咨询问题的完整说明。',prose='## 准备问题\n'+('请先整理需要确认的问题与已有资料。'*12),evidence_ids=['e1'],factual_sentences=[])
            return DraftReview(state='requires_professional_review',issues=[])
    fact=FactBinding('site','官网记载婚姻家庭',Ref('case','raw_evidence',raw_id,1),'婚姻家庭')
    result=generate_draft(Model(),'content','key',(fact,),strategies=[])
    assert result.structured_data['source_aliases']=={'e1':raw_id}


def test_draft_quality_failure_revises_only_the_draft_once():
    from geo_insight.delivery.live_content import generate_draft,Draft,DraftReview
    from geo_insight.delivery.artifacts import FactBinding
    from geo_insight.core.access import Ref
    class Model:
        seed='咨询准备';model_id='controlled';draft_calls=0;reviews=0
        def structured(self,action,text,schema,**kwargs):
            if schema is Draft:
                self.draft_calls+=1
                return Draft(title='咨询准备指南',summary='咨询前的提问与资料整理说明。',prose='## 准备问题\n'+('请记录需要向专业人员确认的问题。'*12),evidence_ids=['e1'],factual_sentences=[])
            assert schema is DraftReview
            self.reviews+=1
            return DraftReview(state='needs_revision' if self.reviews==1 else 'requires_professional_review',issues=['移除未核验的费用暗示'] if self.reviews==1 else [])
    model=Model();fact=FactBinding('site','公开领域为婚姻家庭',Ref('case','raw_evidence','raw-one',1),'婚姻家庭')
    text=generate_draft(model,'content','key',(fact,),strategies=[])
    assert model.draft_calls==model.reviews==2
    assert text.structured_data['editorial_review']['state']=='requires_professional_review'
    assert text.structured_data['editorial_review']['repair_round']==1


def test_editorial_review_identity_tracks_its_actual_input():
    from geo_insight.delivery.live_content import editorial_review_identity
    assert editorial_review_identity('content','key','same-draft','old review') != editorial_review_identity('content','key','same-draft','new review')


def test_grounded_claims_bind_actual_prose_instead_of_internal_source_descriptions():
    from geo_insight.delivery.live_content import bind_reader_claims
    from geo_insight.delivery.artifacts import DraftText,FactBinding
    from geo_insight.core.access import Ref
    source=Ref('case','raw_evidence','original',1)
    facts=(FactBinding('source-1','归档页包含文字：婚姻家庭',source,'专注领域：婚姻家庭'),)
    draft=DraftText('咨询指南','提供咨询准备建议。','页面记载的专注领域包括婚姻家庭。',
        structured_data={'editorial_review':{'declared_claims':['页面记载的专注领域包括婚姻家庭。']}})
    bound=bind_reader_claims(draft,facts)
    assert bound[0].statement==draft.body and bound[0].anchor==facts[0].anchor
    assert bound[0].evidence==source
    assert bind_reader_claims(draft,(facts[0],FactBinding('other','另一页面',Ref('case','raw_evidence','different',1),'原文'))) == (facts[0],FactBinding('other','另一页面',Ref('case','raw_evidence','different',1),'原文'))
