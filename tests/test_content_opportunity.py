def test_content_opportunity_is_conditional_and_keeps_existing_approved_strategy():
    from geo_insight.agent.content_opportunity import content_diagnosis
    snapshot_id = 'snapshot1'
    business = {snapshot_id: {'text': '推荐意图可核对。\n成都婚姻咨询准备哪些材料？', 'sampled_questions': [
        {'question_id': 'Q02', 'prompt': '成都婚姻咨询准备哪些材料？', 'kind': 'knowledge'}]},
        'company1': {'kind': 'company', 'text': '四川青和律师事务所提供婚姻家事咨询'}}
    diagnosis = content_diagnosis(snapshot_id, business, '四川青和律师事务所')
    assert diagnosis['problem_type'] == 'observation_gap'
    assert set(diagnosis['business_evidence_ids']) == {'snapshot1', 'company1'}
    assert '不存在' not in diagnosis['problem_description']
    assert diagnosis['optimization_hypotheses']
    assert diagnosis['evidence_bindings'][0]['quote'] in business[snapshot_id]['text']


def test_new_content_review_cannot_overwrite_existing_approved_strategy():
    from geo_insight.agent.content_opportunity import bound_content_review
    response = {'strategy_id': 'existing', 'passed': True, 'issues': [], 'revision_actions': [], 'next_action': 'done'}
    result = bound_content_review('new-content', response)
    assert result['strategy_id'] == 'new-content'
    assert result['passed'] is False
    assert result['hard_gate_failures'] == ['review_id_mismatch']


def test_shared_knowledge_preserves_both_diagnosis_links():
    from geo_insight.agent.content_opportunity import merge_knowledge
    result = merge_knowledge([{'knowledge_id': 'same', 'diagnosis_ids': ['old']}],
                             [{'knowledge_id': 'same', 'diagnosis_ids': ['new']}])
    assert len(result) == 1
    assert result[0]['diagnosis_ids'] == ['new', 'old']
