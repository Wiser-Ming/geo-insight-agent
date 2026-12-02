"""Research publication conditions from actual search leads and archived rule pages."""
from dataclasses import asdict
from hashlib import sha256
import json
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field

from geo_insight.agent.budgets import AttemptRequest, BudgetExceeded
from geo_insight.agent.business_search import BusinessSearch
from geo_insight.agent.events import append_event
from geo_insight.agent.public_sources import PublicRead, PublicSourceService, _VisibleText
from geo_insight.agent.run_store import RunService
from geo_insight.security.egress import PublicReader
from geo_insight.security.redaction import public_reference_url


class ChannelQueries(BaseModel):
    model_config = ConfigDict(extra='forbid')
    queries: list[str] = Field(max_length=2)


class ChannelPlan(BaseModel):
    model_config = ConfigDict(extra='forbid')
    platform: str
    rule_url: str
    public_entry: str
    policy_quotes: list[str] = Field(min_length=1, max_length=4)
    strategy_ids: list[str] = Field(min_length=1)
    method_ids: list[str] = Field(min_length=1)
    topic: str
    steps: list[str] = Field(min_length=2, max_length=6)


class ChannelPlans(BaseModel):
    model_config = ConfigDict(extra='forbid')
    plans: list[ChannelPlan] = Field(max_length=2)


def validate_channel_plan(plan, pages, strategies, methods):
    errors = []
    page = pages.get(plan['rule_url'])
    if not page or not plan['policy_quotes'] or any(not quote.strip() or len(quote.strip()) < 5
                                                  or quote not in page['text'] for quote in plan['policy_quotes']):
        errors.append('policy_evidence')
    if not page or plan['public_entry'] not in {*page.get('links', []), plan['rule_url']}:
        errors.append('publication_entry')
    if not set(plan['strategy_ids']) <= strategies or not set(plan['method_ids']) <= methods:
        errors.append('strategy_binding')
    return errors


def owned_channel_plans(strategies, business):
    """A verified page establishes an editing destination, never account ownership."""
    content = [s for s in strategies if s['execution_target'] == 'new_content']
    if not content:
        return []
    page = next(((key, row) for key, row in business.items()
                 if row.get('kind') == 'website' and row.get('url') and row.get('text')), None)
    if not page:
        return []
    key, row = page
    return [{'platform': '目标企业官网内容栏目', 'state': 'pending', 'channel_role': 'own_channel',
        'public_entry': row['url'], 'publisher_entry': None,
        'publishing_permission': 'requires_owner_confirmation',
        'account_type': '企业授权的网站编辑账号', 'certification': '由站点所有者确认编辑身份与权限',
        'fees': {'state': 'unknown', 'note': '未获取CMS及维护费用，实施前确认'},
        'official_rules_page': row['url'], 'official_rules_title': '已核验的企业页面，仅证明编辑目的地',
        'evidence': {'kind': 'raw_evidence', 'object_id': key, 'revision': 1},
        'strategy_ids': [s['strategy_id'] for s in content],
        'method_ids': sorted({m for s in content for m in s['geo_method_ids']}),
        'topic': content[0]['title'],
        'steps': ['由企业确认该网站及栏目编辑权限，不提供或猜测后台地址。',
                  '专业人员核对全文事实及引用，完成案例与个人信息审查。',
                  '在预发布环境录入标题、摘要、完整正文及真实依据，检查移动端阅读和内部链接。',
                  '企业批准后由网站负责人发布，归档最终URL和页面版本，再按固定问题复测。'],
        'prerequisites': ['网站所有者确认发布账号、栏目和费用。', '完成行业专业审核。'],
        'limitations': ['公开页面不证明CMS入口、账号归属或发布许可；当前不能立即代发。']}]


def research_channels(store, actor, run, model, strategies, source_domains, *, business=None):
    if not strategies:
        return {'plans': [], 'events': [], 'status': 'no_approved_strategy'}
    owned = owned_channel_plans(strategies, business or {})
    for plan in owned:
        plan['evidence']['project_id'] = actor.project_id
    runs, reader, pages, events = RunService(store), PublicReader(), {}, []
    task = 'publication-channel-research'
    runs.admit_tasks(actor, run, (task,))
    packet = {'goal': model.seed, 'strategies': strategies, 'observed_source_domains': source_domains}
    version = sha256(json.dumps(packet, ensure_ascii=False, sort_keys=True).encode()).hexdigest()[:14]
    try:
        query = model.structured('channel-plan-' + version,
        '根据本次实际策略和行业，提出至多两条查找真实官方投稿、创作发布规则或企业自有栏目条件的搜索词。'
        '每条不超过100字。引用来源不等于可投稿渠道，不推荐政府办事或法院页面作为营销投稿渠道。'
        '现有证据不足时可不给查询。\n' + json.dumps(packet, ensure_ascii=False), ChannelQueries,
            output_tokens=350, task_id='geo-channels')
    except (OSError, RuntimeError, ValueError) as error:
        return {'plans': owned, 'events': events, 'pages': pages,
                'status': 'budget_limited' if isinstance(error,BudgetExceeded) else 'query_incomplete'}
    search = BusinessSearch(store, actor, run, reader)
    for text in query.queries[:2]:
        if len(text) > 100:
            continue
        try:
            urls = search(text)
        except (OSError, RuntimeError, ValueError):
            events.append({'query': text, 'status': 'search_unavailable'})
            continue
        for url in urls[:2]:
            if url in pages or len(pages) >= 4:
                continue
            host = urlsplit(url).hostname
            if not host:
                continue
            allowed = frozenset({host, host.removeprefix('www.'), 'www.' + host.removeprefix('www.')})
            action = 'channel-read-' + sha256(url.encode()).hexdigest()[:24]
            try:
                ticket = runs.reserve(actor, run, AttemptRequest(action, task, 'read_public', 'web_read'))
                source = PublicSourceService(store, reader, {actor.project_id: allowed}).fetch_public(
                    actor, PublicRead(actor.project_id, url, allowed, ticket.timeout), ticket)
                parser = _VisibleText(include_link_targets=True)
                parser.feed(source.snapshot.body.decode('utf-8', errors='replace'))
                parts = [part for part in parser.parts if len(part) >= 3]
                links = [safe for part in parts if (safe := public_reference_url(part))]
                pages[url] = {'url': url, 'text': '\n'.join(parts)[:7000], 'links': links[:30],
                              'evidence': asdict(source.evidence_ref)}
                events.append({'url': url, 'status': 'captured', 'evidence': asdict(source.evidence_ref)})
            except (OSError, RuntimeError, ValueError, PermissionError):
                events.append({'url': url, 'status': 'unavailable'})
    if not pages:
        return {'plans': owned, 'events': events, 'pages': pages, 'status': 'no_accessible_external_rules'}
    content = {'pages': pages, 'approved_strategies': strategies}
    signature = sha256(json.dumps(content, ensure_ascii=False, sort_keys=True).encode()).hexdigest()[:14]
    try:
        response = model.structured('channel-match-' + signature,
        '从实际已读网页中选择至多两项适合已通过策略的条件式发布渠道。'
        'rule_url必须是输入页面，public_entry只能是该页或其中真实链接。逐字引用发布条件policy_quotes。'
        '只有标题或无发布规则的页面不得入选。不要根据被豆包引用就断言可发布；不要声称企业已持有账号或权限。'
        '列出具体主题、操作步骤，并绑定给定strategy_id和geo_method_id。证据不足输出空plans。\n'
        + json.dumps(content, ensure_ascii=False), ChannelPlans, output_tokens=1000, task_id='geo-channels')
    except (OSError, RuntimeError, ValueError) as error:
        return {'plans': owned, 'events': events, 'pages': pages,
                'status': 'budget_limited' if isinstance(error, BudgetExceeded) else 'matching_incomplete'}
    accepted = []
    for value in response.plans:
        plan = value.model_dump()
        methods = {key for item in strategies if item['strategy_id'] in plan['strategy_ids'] for key in item['geo_method_ids']}
        failures = validate_channel_plan(plan, pages, {s['strategy_id'] for s in strategies}, methods)
        if failures:
            events.append({'platform': plan['platform'], 'status': 'rejected', 'failures': failures})
            continue
        accepted.append({**plan, 'state': 'pending', 'channel_role': 'candidate',
            'official_rules_page': plan['rule_url'], 'official_rules_title': plan['platform'] + '发布条件原文',
            'evidence': pages[plan['rule_url']]['evidence'],
            'prerequisites': ['由企业确认自有账号、发布权限和实际费用；完成内容及行业专业审核。']})
    with store.transaction() as con:
        append_event(con, run, 'geo_channel_research', {'count': len(accepted), 'read_pages': len(pages)})
    return {'plans': [*owned,*accepted], 'events': events, 'pages': pages,
            'status': 'conditional_plans' if accepted else 'conditional_owned_channel' if owned else 'no_supported_channel'}
