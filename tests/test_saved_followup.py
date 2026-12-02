import pytest


def test_followup_reads_only_saved_run_results_and_explains_missing_article():
    from geo_insight.delivery.followup import saved_followup
    business = {'actions':[{'title':'核对主标题','steps':['核对原页','提交审核']}],
                'drafts':[], 'knowledge_workflow':{'knowledge_records':[{'title':'用户导向内容','knowledge_id':'m1'}]}}
    result = saved_followup(business, 'methods')
    assert '用户导向内容' in result['answer'] and result['section_id'] == 'answer-knowledge'
    assert '尚未' in saved_followup(business, 'article')['answer']
    with pytest.raises(ValueError): saved_followup(business, 'publish_now')
