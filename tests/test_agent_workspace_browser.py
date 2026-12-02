import asyncio
from playwright.async_api import async_playwright, expect
from geo_insight.core.store import open_store
from test_workbench_home_browser import running_workbench


def test_artifact_workspace_opens_closes_and_filters_history_on_mobile(tmp_path):
    store = open_store(tmp_path / 'business.sqlite3')
    store.init_project('case')
    async def check():
        async with running_workbench(store, 'case') as origin, async_playwright() as pw:
            browser = await pw.chromium.launch()
            page = await browser.new_page(viewport={'width': 390, 'height': 844})
            await page.goto(origin)
            await page.evaluate('''async () => {
                const {mountArtifacts} = await import('/static/agent-workspace.js');
                const root = document.getElementById('home-answer'); root.hidden=false;
                root.innerHTML='<section id="answer-knowledge"><h3>专业知识方法</h3><p>实际原文定位</p></section>';
                mountArtifacts(root,[root.firstElementChild]);
            }''')
            await page.get_by_role('button', name='打开专业知识方法').click()
            await expect(page.locator('#artifact-workspace')).to_be_visible()
            await expect(page.locator('#artifact-workspace')).to_contain_text('实际原文定位')
            await page.keyboard.press('Escape')
            await expect(page.locator('#artifact-workspace')).to_be_hidden()
            assert await page.evaluate('document.documentElement.scrollWidth <= innerWidth')
            await browser.close()
    asyncio.run(check())


def test_synthetic_demo_is_explicit_and_does_not_submit_live_requests(tmp_path):
    store = open_store(tmp_path / 'business.sqlite3'); store.init_project('case')
    async def check():
        async with running_workbench(store, 'case') as origin, async_playwright() as pw:
            browser = await pw.chromium.launch(); page = await browser.new_page()
            submits = []
            page.on('request', lambda r: submits.append(r.url) if r.method == 'POST' and '/geo-runs' in r.url else None)
            await page.goto(origin + '/?demo=1')
            await expect(page.locator('#demo-notice')).to_contain_text('Synthetic Demo')
            await expect(page.locator('#home-answer')).to_contain_text('合成')
            await page.locator('[data-artifact-id="answer-knowledge"]').click()
            await expect(page.locator('#artifact-workspace')).to_contain_text('示例知识卡')
            assert submits == []
            await browser.close()
    asyncio.run(check())
