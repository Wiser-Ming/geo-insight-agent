import asyncio

from playwright.async_api import async_playwright, expect

from geo_insight.core.store import open_store
from test_workbench_home_browser import running_workbench


def test_home_renders_target_diagnosis_and_actual_knowledge_evidence(tmp_path):
    store = open_store(tmp_path / 'business.sqlite3')
    actor = store.init_project('case')

    async def check():
        async with running_workbench(store, actor.project_id) as origin, async_playwright() as playwright:
            browser = await playwright.chromium.launch()
            page = await browser.new_page(viewport={'width': 390, 'height': 844})
            await page.goto(origin)
            await page.evaluate('''async () => {
                const {renderHomeAnswer} = await import('/static/workbench-answer.js');
                renderHomeAnswer({businessDelivery: {status: 'partial', scope: {included: 2, planned: 10},
                  findings: [], actions: [], sources: [], groups: [], open_items: [],
                  website_changes: [{before: {body: ['原页面完整正文']},
                    proposed: {title: '服务页面', body: '建议完整正文', h1: '婚姻家庭服务'},
                    page_url: 'https://firm.example/service'}],
                  knowledge_workflow: {target_selection: {selected_candidate: {name: '青和事务所',
                    potential_opportunities: ['服务页面需要具体材料说明'], public_evidence: [],
                    visibility: {sample_n: 2, mention_n: 1, candidate_mention_n: 0}}, competitors: [],
                    observation_comparisons: [{name:'远川事务所',raw_mention_n:1,sample_n:2,raw_mention_members:[],intent_groups:{},verified_company_facts:[]}]},
                    diagnoses: [{diagnosis_id: 'd1', problem_description: '细分服务材料说明不足',
                      confirmed_findings: ['已读取服务页面'], optimization_hypotheses: ['补充材料清单后复测'],
                      evidence_bindings: [{evidence_id: 'page1', quote: '服务页面原文'}]}],
                    knowledge_records: [{knowledge_id: 'm1', title: '来源支持核验', limitations: ['不代表豆包规则'],
                      applicable_conditions: ['有可读取原文'], source_refs: [{source_id: 'P02',
                      chunk_id: 'chunk1', document_title: 'Verifiability', page_numbers: [4],
                      quote: 'Original supported quote', source_url: 'https://arxiv.org/abs/2304.09848'}]}],
                    knowledge_queries: [{query: '如何核验来源', knowledge_ids: ['m1']}], review: []}},
                  detail: {plan: {slots: [{prompt: '成都离婚律师推荐'}]}}, shareUrl: location.href});
              }''')
            await expect(page.locator('#answer-target')).to_contain_text('青和事务所')
            await expect(page.locator('#answer-observation-competitors')).to_contain_text('远川事务所')
            await expect(page.locator('#answer-diagnosis')).to_contain_text('补充材料清单后复测')
            await expect(page.locator('#answer-knowledge')).to_contain_text('来源支持核验')
            await page.locator('[data-artifact-id="answer-knowledge"]').click()
            await page.locator('#answer-knowledge summary').first.click()
            await expect(page.locator('#answer-knowledge')).to_contain_text('Original supported quote')
            await expect(page.locator('#answer-website .answer-full-text')).to_have_count(2)
            await expect(page.locator('#answer-website .answer-full-text').first).to_be_hidden()
            assert await page.evaluate('document.documentElement.scrollWidth <= innerWidth')
            await browser.close()

    asyncio.run(check())
