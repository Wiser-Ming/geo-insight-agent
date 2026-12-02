from test_opportunity import _study
from test_imports import project


def test_raw_brand_presence_does_not_depend_on_annotation_or_company_fact_verification(project):
    from geo_insight.casework.competitor_comparison import compare_observed_brands
    name='青禾律师事务所';scope=_study(project,[([name],[]),([name],[]),([],[])])
    store,actor,run,snapshot,analysis=scope
    members=[r['observation_id'] for r in analysis['observations']]
    rows=[{'name':name,'identity_key':name,'mentions':[{'observation_id':members[0],'intent':'选择','review':'pending_review','stance':'recommended'}],
           'eligibility':{'identity_supported':False,'target_service_supported':False},'public_evidence':[]}]
    result=compare_observed_brands(store,actor,rows,members,target_name=None)
    assert result[0]['raw_mention_n']==2 and result[0]['sample_n']==3
    assert result[0]['raw_mention_members']==members[:2]
    assert result[0]['recommendation_rate'] is None
    assert result[0]['verified_company_facts']==[]
