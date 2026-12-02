from geo_insight.agent.business_search import parse_search_results


def test_search_results_are_real_result_links_and_keep_provenance():
    html = '<li class="b_algo"><h2><a href="https://firm.example/service">机构官网</a></h2></li><a href="https://advert.example/">广告</a>'
    result = parse_search_results(html)
    assert result == ('https://firm.example/service',)


def test_blocked_or_empty_search_is_not_replaced_with_invented_domains():
    assert parse_search_results('<h1>请完成验证</h1>') == ()


def test_pending_brand_is_not_confirmed_partial_visibility():
    from geo_insight.casework.opportunity import _rank_candidates
    rows = [{'observation_id': 'one', 'group': 'recommendation', 'intent': '选择',
             'extraction_state': 'pending_review', 'extraction_coverage': 'partial',
             'entities': [{'name': '测试机构', 'kind': 'brand', 'stance': 'recommended', 'anchor_matches_original': True}]},
            {'observation_id': 'two', 'group': 'recommendation', 'intent': '选择',
             'extraction_state': 'approved', 'extraction_coverage': 'complete', 'entities': []}]
    candidates, _ = _rank_candidates({'observations': rows}, {'one', 'two'}, None)
    assert candidates[0]['visibility']['partial_presence_confirmed'] is False


def test_fourth_candidate_search_is_within_the_four_candidate_policy():
    from geo_insight.agent.business_search import BusinessSearch
    # A cached fourth request consumes no network call but must still be reachable.
    search=object.__new__(BusinessSearch)
    search.calls=3; search.store=None; search.actor=None; search.run=None; search.provider=object()
    search._api_search=lambda *args: ('https://fourth.example/',)
    assert search('第四家机构 官网') == ('https://fourth.example/',)
