"""A content opportunity from sampled needs and a verified business, not an invented site defect."""


def content_diagnosis(snapshot_id, business, name):
    questions = business[snapshot_id].get('sampled_questions', [])
    question = next((q for q in questions if q.get('kind') == 'knowledge'), next(iter(questions), None))
    company = next(((key, value) for key, value in business.items() if value.get('kind') in {'company', 'website'}
                    and value.get('text')), None)
    if not question or not company or question.get('prompt') not in business[snapshot_id]['text']:
        return None
    key, page = company
    anchor = next((line for line in page['text'].splitlines() if len(line) >= 4), page['text'][:160])[:160]
    return {'diagnosis_id': 'sampled-content-opportunity', 'problem_type': 'observation_gap',
        'problem_description': f'本轮实际采样包含「{question["prompt"]}」，可结合{name}已核验业务形成咨询准备类内容方案。',
        'business_evidence_ids': [snapshot_id, key],
        'evidence_bindings': [{'evidence_id': snapshot_id, 'quote': question['prompt']},
                              {'evidence_id': key, 'quote': anchor}],
        'confirmed_findings': ['该问题来自本轮已归档采样；企业身份和相关业务已通过资格检查。'],
        'optimization_hypotheses': ['回应实际问题的内容可能帮助用户准备咨询，效果需实施后复测。'],
        'limitations': ['未据此认定企业全站缺少该主题；未承诺平台收录或推荐效果。'],
        'knowledge_query': question['prompt'] + ' 用户需求 可靠内容', 'domain': 'content_marketing'}


def bound_content_review(strategy_id, response):
    response = response or {}
    mismatch = response.get('strategy_id') != strategy_id
    return {**response, 'strategy_id': strategy_id,
            'passed': bool(not mismatch and response.get('passed') and not response.get('issues')),
            'hard_gate_failures': ['review_id_mismatch'] if mismatch else []}


def merge_knowledge(existing, added):
    records = {row['knowledge_id']: row for row in existing}
    for row in added:
        previous = records.get(row['knowledge_id'], {})
        records[row['knowledge_id']] = {**row, 'diagnosis_ids': sorted(
            set(previous.get('diagnosis_ids', [])) | set(row.get('diagnosis_ids', [])))}
    return list(records.values())


def preserve_approved(state, replacements):
    approved = {r['strategy_id'] for r in state.get('review', []) if r.get('passed')}
    retained = [s for s in state.get('strategies', []) if s['strategy_id'] in approved]
    revised = [s for s in replacements if s['strategy_id'] not in approved]
    return [*retained, *revised], [r for r in state.get('review', []) if r['strategy_id'] in approved]


def review_consistent(opinion):
    if opinion.get('passed'):
        return not opinion.get('issues') and opinion.get('next_action') == 'done'
    return bool(opinion.get('issues')) and opinion.get('next_action') != 'done'
