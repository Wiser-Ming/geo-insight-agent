from geo_insight.delivery.business_delivery import apply_grounded_plan


def test_grounded_plan_uses_only_approved_strategies_and_removes_unbound_drafts():
    plan = {'actions': [{'key': 'generic'}], 'editorial_drafts': [{'kind': 'article'}], 'open_items': [],
            'generation': {}, 'channel_candidates': [{'platform': 'unverified'}]}
    grounded = {'strategies': [], 'status': 'partial', 'knowledge_base_version': 'v1', 'errors': []}
    result = apply_grounded_plan(plan, grounded)
    assert result['actions'] == []
    assert result['editorial_drafts'] == []
    assert result['channel_candidates'] == []
    assert result['knowledge_workflow'] == grounded
