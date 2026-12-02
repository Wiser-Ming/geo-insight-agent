from geo_insight.delivery.channel_research import validate_channel_plan


def test_owned_destination_does_not_suppress_external_rule_research(monkeypatch):
    from contextlib import nullcontext
    from geo_insight.delivery.channel_research import research_channels,ChannelQueries
    from geo_insight.core.access import Ref
    class Runs:
        def __init__(self,*args): pass
        def admit_tasks(self,*args): pass
    class Store:
        def transaction(self): return nullcontext(None)
    class Model:
        seed='咨询准备'; calls=0
        def structured(self,*args,**kwargs):
            self.calls+=1
            return ChannelQueries(queries=[])
    class Actor: project_id='p'
    monkeypatch.setattr('geo_insight.delivery.channel_research.RunService',Runs)
    monkeypatch.setattr('geo_insight.delivery.channel_research.BusinessSearch',lambda *a:None)
    monkeypatch.setattr('geo_insight.delivery.channel_research.append_event',lambda *a:None)
    model=Model()
    result=research_channels(Store(),Actor(),Ref('p','run','r',1),model,
        [{'strategy_id':'s','geo_method_ids':['m'],'execution_target':'new_content','title':'咨询准备'}],[],
        business={'raw':{'kind':'website','url':'https://firm.example/','text':'官网'}})
    assert model.calls==1
    assert result['plans'][0]['channel_role']=='own_channel'


def test_channel_plan_requires_read_rule_quote_actual_entry_and_adopted_strategy():
    pages = {'https://publisher.example/rules': {'text': '作者须完成实名验证。', 'links': ['https://publisher.example/submit']}}
    plan = {'rule_url': 'https://publisher.example/rules', 'public_entry': 'https://publisher.example/submit',
            'policy_quotes': ['作者须完成实名验证。'], 'strategy_ids': ['s1'], 'method_ids': ['m1']}
    assert validate_channel_plan(plan, pages, {'s1'}, {'m1'}) == []
    plan['public_entry'] = 'https://invented.example/'
    assert 'publication_entry' in validate_channel_plan(plan, pages, {'s1'}, {'m1'})
    plan['policy_quotes'] = ['无需账号直接发布']
    assert 'policy_evidence' in validate_channel_plan(plan, pages, {'s1'}, {'m1'})


def test_empty_or_whitespace_rule_quote_cannot_approve_a_publication_plan():
    pages = {'https://publisher.example/rules': {'text': '作者须实名。', 'links': []}}
    plan = {'rule_url': 'https://publisher.example/rules', 'public_entry': 'https://publisher.example/rules',
            'policy_quotes': [''], 'strategy_ids': ['s1'], 'method_ids': ['m1']}
    assert 'policy_evidence' in validate_channel_plan(plan, pages, {'s1'}, {'m1'})
