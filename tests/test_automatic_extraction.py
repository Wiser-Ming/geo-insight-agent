from test_bootstrap import implementation


def test_automatic_candidates_anchor_names_and_leave_recommendation_unreviewed():
    extract = implementation("analytics.automatic")
    answer = "第1项：四川示例律师事务所。与其他机构的对比仍需核查。"
    result = extract.extract_visible_candidates(answer)
    assert result.coverage == "partial"
    assert len(result.mentions) == 1
    item = result.mentions[0]
    assert item.name == "四川示例律师事务所"
    assert answer[item.start:item.start + len(item.quote)] == item.quote
    assert item.rank is None and item.stance == "mention"
