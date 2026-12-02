import asyncio
from playwright.async_api import async_playwright,expect
from geo_insight.core.store import open_store
from test_workbench_home_browser import running_workbench


def test_heading_scope_and_nonblocking_notes_are_clear_in_ui_and_download(tmp_path):
    store=open_store(tmp_path/'business.sqlite3');store.init_project('case')
    async def check():
        async with running_workbench(store,'case') as origin,async_playwright() as p:
            browser=await p.chromium.launch()
            page=await browser.new_page(viewport={'width':390,'height':844})
            await page.goto(origin)
            await page.evaluate('''async ()=>{
              const {renderHomeAnswer}=await import('/static/workbench-answer.js');
              renderHomeAnswer({businessDelivery:{status:'ready_for_review',scope:{included:1,planned:1},findings:[],groups:[],actions:[],sources:[],open_items:[],
                drafts:[{kind:'article',title:'专业审阅的咨询指南',body:'读者正文',state:'pending_review',quality_issues:['需由专业人员核实来源含义']},
                        {kind:'article',title:'需要修改的咨询指南',body:'读者正文',state:'needs_revision',quality_issues:['删除未证实的价格']}],
                website_changes:[{page_url:'https://firm.example/service',before:{title:['原有页面Title'],meta_description:[],h1:['原主标题'],h2:['原二级结构'],body:['原页片段'],internal_links:['https://firm.example/contact']},
                  proposed:{title:'原有页面Title',meta:'',h1:'新主标题',body:'原页片段',structured_data:{grounded_change:{modified_fields:['h1'],body_scope:'archived_excerpt_unchanged'}}}}]},
                detail:{plan:{slots:[]}},shareUrl:location.href});
            }''')
            await page.locator('[data-artifact-id="answer-drafts"]').click()
            notes=page.locator('#answer-drafts .answer-draft')
            await notes.nth(0).locator('summary').click()
            await expect(notes.nth(0)).to_contain_text('审核提示')
            await expect(notes.nth(0)).not_to_contain_text('需修改的问题')
            await notes.nth(1).locator('summary').click()
            await expect(notes.nth(1)).to_contain_text('需修改的问题')
            await page.keyboard.press('Escape')
            await page.locator('[data-artifact-id="answer-website"]').click()
            section=page.locator('#answer-website')
            await expect(section).to_contain_text('本次仅修改主标题')
            await expect(section).not_to_contain_text('展开建议完整正文')
            await expect(section.locator('.answer-website-fields dd').nth(7)).to_contain_text('原二级结构')
            await expect(section.locator('.answer-website-fields dd').nth(3)).to_contain_text('保持不变')
            await expect(section.locator('.answer-website-fields dd').nth(11)).to_contain_text('未提出链接改动')
            async with page.expect_download() as pending:
                await page.get_by_role('button',name='下载官网改稿',exact=True).click()
            download=await pending.value;path=tmp_path/'scope.md';await download.save_as(path)
            assert '原文片段' in path.read_text(encoding='utf-8')
            assert await page.evaluate('document.documentElement.scrollWidth<=innerWidth')
            await browser.close()
    asyncio.run(check())
