from geo_insight.agent.events import RunEvent
from geo_insight.web.events import public_event


def test_business_knowledge_progress_preserves_public_queries_but_redacts_credentials():
    event = public_event(RunEvent(1, 'geo_strategy_retrieval', '2026-12-02T00:00:00Z', {
        'query': '官网服务内容如何优化', 'knowledge_ids': ['a123'], 'round': 0,
        'cookie': 'sensitive'}))
    assert event.kind == 'geo_strategy_retrieval'
    assert event.data['query'] == '官网服务内容如何优化'
    assert event.data['knowledge_ids'] == ['a123']
    assert 'cookie' not in event.data
