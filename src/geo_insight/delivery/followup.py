"""Finite follow-ups answer from a saved report, with no new provider calls."""


def saved_followup(business, topic):
    workflow = business.get('knowledge_workflow') or {}
    if topic == 'methods':
        names = [r['title'] for r in workflow.get('knowledge_records', [])]
        answer = '本次实际保存的方法依据：' + '；'.join(names) if names else '本次尚未保存可回查的专业方法。'
        section = 'answer-knowledge'
    elif topic == 'article':
        drafts = [r for r in business.get('drafts', []) if r.get('kind') == 'article']
        answer = ('已保存完整待审稿：' + '；'.join(r['title'] for r in drafts)) if drafts else '本次尚未形成通过核心检查的完整文章，不能把提纲视为完整交付。'
        section = 'answer-drafts'
    elif topic == 'website':
        pages = business.get('website_changes', [])
        answer = ('已保存官网待审方案：' + '；'.join(r.get('page_url') or '条件式方案' for r in pages)) if pages else '本次尚未形成有真实页面支持的官网改稿。'
        section = 'answer-website'
    elif topic == 'retest':
        answer = (business.get('retest') or {}).get('comparison_conditions') or '本次尚未保存复测方案。'
        section = 'answer-retest'
    else:
        raise ValueError('仅支持查看本次的方法、文章、官网与复测；任意多轮研究尚未实现。')
    return {'answer': answer, 'section_id': section, 'source': 'saved_report', 'new_model_calls': 0}
