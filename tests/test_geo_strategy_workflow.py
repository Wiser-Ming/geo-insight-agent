from geo_insight.agent.geo_strategy import validate_strategy
import pytest
from pydantic import ValidationError


def test_strategy_identifiers_cannot_merge_rejected_and_passed_items():
    from geo_insight.agent.geo_strategy import Strategies, Strategy
    item = Strategy(strategy_id='same', title='服务介绍', diagnosis_id='d1', business_objective='解释服务',
                    business_evidence_ids=['real'], geo_method_ids=['m1'], applicability_explanation='条件满足',
                    execution_target='new_content', execution_steps=['复核原件', '生成文稿'],
                    responsible_role='内容编辑', prerequisites=['专业审核'], deliverables=['待审稿'],
                    priority='high', acceptance_criteria=['来源可回查'], risks=[])
    with pytest.raises(ValidationError):
        Strategies(strategies=[item, item], excluded_methods=[])


def test_strategy_cannot_be_approved_without_verified_company():
    strategy = {'diagnosis_id': 'd1', 'business_evidence_ids': ['real'], 'geo_method_ids': ['m1'],
                'execution_steps': ['核对', '改稿'], 'acceptance_criteria': ['来源一致'],
                'execution_target': 'new_content', 'prerequisites': []}
    failures = validate_strategy(strategy, {'d1': {'business_evidence_ids': ['real']}},
                                 {'m1': {'source_refs': [{'chunk_id': 'chunk'}]}}, {'real'}, set(),
                                 company_verified=False)
    assert 'company_identity' in failures


def test_strategy_rejects_unverified_url_hidden_in_target_description():
    strategy = {'diagnosis_id': 'd1', 'business_evidence_ids': ['real'], 'geo_method_ids': ['m1'],
                'execution_steps': ['核对', '改稿'], 'acceptance_criteria': ['来源一致'],
                'execution_target': '在账号发布 HTTPS://unverified.example/', 'prerequisites': []}
    failures = validate_strategy(strategy, {'d1': {'business_evidence_ids': ['real']}},
                                 {'m1': {'source_refs': [{'chunk_id': 'chunk'}]}}, {'real'}, set())
    assert 'execution_target' in failures


def test_strategy_rejects_unknown_business_and_method_references():
    strategy = {"diagnosis_id": "d1", "business_evidence_ids": ["invented"],
                "geo_method_ids": ["m1"], "execution_steps": ["完成页面修改"],
                "acceptance_criteria": ["比对页面"], "prerequisites": [], "execution_target": "https://example.org/"}
    failures = validate_strategy(strategy, {"d1": {"business_evidence_ids": ["real"]}},
                                 {"m1": {"source_refs": [{"chunk_id": "chunk"}]}}, {"real"}, set())
    assert "business_evidence" in failures
    assert "execution_target" in failures


@pytest.mark.parametrize('text,blocked',[
    ('采用Google编辑方法，不是豆包内部规则，不保证排名提升。',False),
    ('该方法属于豆包内部规则，保证排名提升。',True),
    ('没有验证，仍然保证排名提升。',True),
    ('可参考内容方法；必然提升推荐率。',True),
    ('无法保证排名提升。',False),
    ('不意味着必然提升推荐率。',False),
    ('不能不保证排名提升。',True),
    ('不得不保证排名提升。',True),
])
def test_applicability_disclaimer_is_not_misclassified_as_a_platform_guarantee(text,blocked):
    strategy={'diagnosis_id':'d1','business_evidence_ids':['real'],'geo_method_ids':['m1'],
      'execution_steps':['核对事实','提交审核'],'acceptance_criteria':['来源一致'],
      'execution_target':'new_content','applicability_explanation':text}
    failures=validate_strategy(strategy,{'d1':{'business_evidence_ids':['real']}},
      {'m1':{'source_refs':[{'chunk_id':'chunk'}]}},{'real'},set())
    assert ('unsupported_effect' in failures) is blocked


def test_review_contract_separates_nonblocking_notes_and_requires_real_rejection_action():
    from geo_insight.agent.content_opportunity import review_consistent
    assert review_consistent({'passed':True,'issues':[],'notes':['仍需专业审核'],'next_action':'done'})
    assert not review_consistent({'passed':True,'issues':['条件已写明，不阻断'],'next_action':'done'})
    assert not review_consistent({'passed':False,'issues':['无实质问题'],'next_action':'done'})
    assert review_consistent({'passed':False,'issues':['证据ID错误'],'next_action':'revise'})
