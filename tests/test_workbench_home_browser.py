import asyncio
from contextlib import asynccontextmanager
from dataclasses import asdict
from datetime import datetime, timedelta, timezone
import json
import socket
import random

from playwright.async_api import async_playwright, expect
import uvicorn

from geo_insight.agent.budgets import BudgetPolicy
from geo_insight.agent.events import append_event
from geo_insight.agent.live import LiveModel
from geo_insight.agent.models import ScriptedProvider
from geo_insight.casework.questions import Question
from geo_insight.collection.planning import SamplingProfile, freeze_plan
from geo_insight.collection.doubao_page import BrowserCollectionError
from geo_insight.collection.scheduler import CollectionService
from geo_insight.core.store import open_store
from geo_insight.web.app import WebSettings, create_app
from geo_insight.web.events import public_event
from test_collection_approval import FakeCollector, _permission
from test_collection_snapshot_version import ControlledFixtureCollector, _first_pass, _run_fixture


@asynccontextmanager
async def running_workbench(store, project):
    with socket.socket() as listener:
        # Windows ephemeral selection may return a Chromium-blocked port (e.g.6669).
        for _ in range(100):
            try:
                listener.bind(("127.0.0.1", random.randrange(12000, 60000)))
                break
            except OSError:
                continue
        origin = f"http://127.0.0.1:{listener.getsockname()[1]}"
        app = create_app(WebSettings(store.path.parent, origin, project), store)
        server = uvicorn.Server(uvicorn.Config(app, log_level="warning", ws="none", timeout_graceful_shutdown=4))
        serving = asyncio.create_task(server.serve(sockets=[listener]))
        try:
            async with asyncio.timeout(10):
                while not server.started:
                    await asyncio.sleep(.02)
            yield origin
        finally:
            server.should_exit = True
            await asyncio.wait_for(serving, 10)


def test_composer_stays_visible_on_desktop_and_narrow_screen(tmp_path, monkeypatch):
    store = open_store(tmp_path / "business.sqlite3")
    actor = store.init_project("case")
    monkeypatch.setattr(LiveModel, "configured", lambda: LiveModel("case", "deepseek-flash", 100_000,
                                                                  ScriptedProvider([])))
    now = datetime.now(timezone.utc)
    questions = [Question(f"Q{i:02}", f"成都家事法律服务问题 {i}", "recommendation", "服务")
                 for i in range(1, 6)]
    plan = freeze_plan(store, actor, questions[0].prompt, questions, SamplingProfile(question_count=5, repetitions=2),
                       now - timedelta(seconds=1), now + timedelta(minutes=5))
    run = CollectionService(store).create(actor, plan, "fixture", BudgetPolicy(cost_limit_micros=0))

    async def check():
        async with running_workbench(store, actor.project_id) as origin, async_playwright() as playwright:
            browser = await playwright.chromium.launch()
            for width, height in ((1440, 900), (390, 844)):
                page = await browser.new_page(viewport={"width": width, "height": height})
                try:
                    await page.goto(origin)
                    composer = page.locator("#home-composer")
                    await expect(composer).to_be_in_viewport()
                    await expect(page.get_by_role("button", name="采样设置")).to_contain_text("5 题 × 2 轮")
                    await expect(page.locator("#home-usage")).to_contain_text("DeepSeek")
                    await expect(page.locator("#home-usage")).to_contain_text("¥0.10")
                    await page.locator("#collection-seed").fill("下一次的新研究")
                    history = page.locator("#collection-existing")
                    if not await history.is_visible():
                        toggle = page.get_by_role("button", name="研究历史")
                        await toggle.click()
                        await page.locator("#collection-seed").focus()
                        await expect(toggle).to_have_attribute("aria-expanded", "false")
                        await toggle.click()
                    await history.select_option(run.object_id)
                    await expect(page.locator("#collection-progress")).to_contain_text("0/10")
                    await expect(page.locator("#collection-seed")).to_have_value("下一次的新研究")
                    await expect(page.locator("#home-usage")).to_contain_text("¥0.00")
                    scroll = page.locator("#home-scroll")
                    await scroll.evaluate("(element) => { element.scrollTop = element.scrollHeight; }")
                    await expect(composer).to_be_in_viewport()
                    assert await page.evaluate("document.documentElement.scrollWidth === innerWidth")
                finally:
                    await page.close()
            await browser.close()

    asyncio.run(check())


def test_home_renders_full_answer_with_inline_evidence_and_without_navigation(tmp_path):
    store, actor, service, run, collector = _run_fixture(tmp_path, ControlledFixtureCollector(), repetitions=1)

    async def check():
        await _first_pass(tmp_path, store, actor, service, run, collector)
        async with running_workbench(store, actor.project_id) as origin, async_playwright() as playwright:
            browser = await playwright.chromium.launch()
            for width, height in ((1440, 900), (390, 844)):
                page = await browser.new_page(viewport={"width": width, "height": height})
                await page.context.grant_permissions(["clipboard-read", "clipboard-write"])
                await page.goto(f"{origin}/?run={run.object_id}#workbench")
                answer = page.locator("#home-answer")
                await expect(answer.get_by_role("heading", name="关键结论")).to_be_visible()
                await expect(answer.get_by_role("button", name="打开接下来怎么做")).to_be_visible()
                await expect(answer.get_by_role("button", name="打开复测计划")).to_be_visible()
                await answer.get_by_role('button', name='打开渠道与稿件').click()
                await page.locator('#artifact-workspace').get_by_text("短视频脚本", exact=True).click()
                await expect(page.locator('#artifact-workspace').get_by_text("选择前先记下你最想解决的一件事。", exact=False)).to_be_visible()
                await page.get_by_role('button', name='收起研究成果').click()
                await answer.get_by_role("button", name="复制答复", exact=True).click()
                clipboard = await page.evaluate("navigator.clipboard.readText()")
                assert "## 复测计划" in clipboard and "&answer=1&proof=" in clipboard
                evidence = answer.get_by_role("button", name="查看依据").first
                await evidence.click()
                dialog = page.get_by_role("dialog", name="查看依据")
                await expect(dialog).to_be_visible()
                await dialog.get_by_role("button", name="查看原回答").first.click()
                await expect(dialog.get_by_text("identical response", exact=False)).to_be_visible()
                await expect(dialog).not_to_contain_text("SHA-256")
                await page.keyboard.press("Escape")
                await expect(dialog).to_be_hidden()
                await expect(evidence).to_be_focused()
                assert page.url.endswith("#workbench")
                await page.goto(f"{origin}/?run={run.object_id}&answer=1&proof=finding-1#workbench")
                await expect(dialog).to_be_visible()
                await page.close()
            await browser.close()

    asyncio.run(check())


def test_partial_result_remains_readable_while_later_stage_is_pending(tmp_path):
    store, actor, service, run, collector = _run_fixture(tmp_path, ControlledFixtureCollector(), repetitions=1)

    async def check():
        await _first_pass(tmp_path, store, actor, service, run, collector)
        with store.transaction() as con:
            con.execute("UPDATE collection_research SET delivery=NULL WHERE project_id=? AND run_id=?",
                        (actor.project_id, run.object_id))
        async with running_workbench(store, actor.project_id) as origin, async_playwright() as playwright:
            browser = await playwright.chromium.launch()
            page = await browser.new_page()
            await page.goto(f"{origin}/?run={run.object_id}#workbench")
            answer = page.locator("#home-answer")
            await expect(answer).to_contain_text("已有分析，业务答复待生成")
            await expect(answer.get_by_role("heading", name="关键结论")).to_be_visible()
            await expect(answer.get_by_role("button", name="生成业务答复")).to_be_visible()
            await expect(answer.get_by_role("heading", name="渠道与稿件")).to_be_hidden()
            await browser.close()

    asyncio.run(check())


def test_home_shows_reconciliation_and_preserves_context_on_reconnect(tmp_path):
    store = open_store(tmp_path / "business.sqlite3")
    actor = store.init_project("case")
    now = datetime.now(timezone.utc)
    prompt = "成都离婚律师推荐的未决问题"
    plan = freeze_plan(store, actor, prompt, [Question("Q01", prompt, "recommendation", "选择")],
                       SamplingProfile(question_count=1, repetitions=2),
                       now - timedelta(seconds=1), now + timedelta(minutes=5))
    service = CollectionService(store, _permission(now, slots=2))
    run = service.create(actor, plan, "browser_live", BudgetPolicy(cost_limit_micros=0))

    class UnconfirmedCollector(FakeCollector):
        async def collect(self, slot, ticket, before_submit, after_submit):
            before_submit(None)
            raise BrowserCollectionError("submission_unconfirmed")

    async def check():
        assert await service.advance(actor, run, UnconfirmedCollector()) == "awaiting_reconciliation"
        service.record_outcome(actor, run, "awaiting_reconciliation")
        with store.transaction() as con:
            append_event(con, run, "collection_metrics", {"state": "collection_blocked"})
        first = public_event(service.runs.event_page(actor, run, 0, 1)[0])
        async with running_workbench(store, actor.project_id) as origin, async_playwright() as playwright:
            browser = await playwright.chromium.launch()
            page = await browser.new_page()
            rejected, replayed = asyncio.Event(), asyncio.Event()

            async def event_page(route):
                if not rejected.is_set():
                    assert route.request.url.endswith(f"?after={first.sequence}")
                    rejected.set()
                    await route.fulfill(status=409, json={"detail": "游标已过期"})
                else:
                    replayed.set()
                    await route.continue_()

            async def interrupted_stream(route):
                await route.fulfill(content_type="text/event-stream",
                                    body=f"id: {first.sequence}\ndata: {json.dumps(asdict(first))}\n\n")

            await page.route(f"**/runs/{run.object_id}/events*", interrupted_stream)
            await page.route(f"**/runs/{run.object_id}/event-page*", event_page)
            await page.goto(f"{origin}/?run={run.object_id}")
            await expect(page.locator("#home-stage-sampling")).to_contain_text("提交待核对")
            await expect(page.get_by_role("button", name="保留未决记录并继续")).to_be_visible()
            await asyncio.wait_for(replayed.wait(), 5)
            await expect(page.locator("#home-latest-event")).to_contain_text("采样")
            await expect(page.locator("#home-event-status")).to_contain_text("过程已记录")
            await expect(page.locator("#home-title")).to_have_text(prompt)
            await page.get_by_role("button", name="暂停", exact=True).click()
            await expect(page.locator("#home-latest-event")).to_have_text("采样暂停")
            await browser.close()

    asyncio.run(check())


def test_home_with_expired_native_captcha_shows_closed_controls(tmp_path):
    store = open_store(tmp_path / "business.sqlite3")
    actor = store.init_project("case")
    now = datetime.now(timezone.utc)
    prompt = "等待人工验证的问题"
    plan = freeze_plan(store, actor, prompt, [Question("Q01", prompt, "recommendation", "选择")],
                       SamplingProfile(question_count=1, repetitions=1),
                       now - timedelta(seconds=1), now + timedelta(minutes=5))
    service = CollectionService(store, _permission(now))
    run = service.create(actor, plan, "browser_live", BudgetPolicy(cost_limit_micros=0))

    def challenge():
        raise BrowserCollectionError("captcha_required")

    async def check():
        assert await service.advance(actor, run, FakeCollector(on_before=challenge)) == "awaiting_operator"
        async with running_workbench(store, actor.project_id) as origin, async_playwright() as playwright:
            browser = await playwright.chromium.launch()
            page = await browser.new_page()
            await page.clock.set_fixed_time(now + timedelta(minutes=6))
            await page.goto(f"{origin}/?run={run.object_id}")
            await expect(page.locator("#home-stage-sampling")).to_contain_text("采样窗口结束")
            await expect(page.locator("#captcha-instructions")).to_contain_text("采样窗口或预算已结束")
            await expect(page.get_by_role("button", name="打开验证窗口")).to_be_hidden()
            await browser.close()

    asyncio.run(check())


def test_home_ignores_late_events_from_previously_selected_run(tmp_path):
    store = open_store(tmp_path / "business.sqlite3")
    actor = store.init_project("case")
    now = datetime.now(timezone.utc)
    service = CollectionService(store)
    runs = []
    prompts = ("第一份研究的原题", "第二份研究的原题")
    for prompt in prompts:
        plan = freeze_plan(store, actor, prompt, [Question("Q01", prompt, "recommendation", "选择")],
                           SamplingProfile(question_count=1, repetitions=1),
                           now - timedelta(seconds=1), now + timedelta(minutes=5))
        runs.append(service.create(actor, plan, "fixture", BudgetPolicy(cost_limit_micros=0)))

    async def check():
        await _first_pass(tmp_path, store, actor, service, runs[0], ControlledFixtureCollector())
        async with running_workbench(store, actor.project_id) as origin, async_playwright() as playwright:
            browser = await playwright.chromium.launch()
            page = await browser.new_page()
            first_read, release, finished = asyncio.Event(), asyncio.Event(), asyncio.Event()

            async def hold_first(route):
                response = await route.fetch()
                first_read.set()
                await release.wait()
                await route.fulfill(response=response)
                finished.set()

            await page.route(f"**/geo-runs/{runs[0].object_id}", hold_first)
            await page.goto(f"{origin}/?run={runs[0].object_id}")
            try:
                await asyncio.wait_for(first_read.wait(), 5)
                await page.locator("#collection-existing").select_option(runs[1].object_id)
                await expect(page.locator("#home-stage-sampling")).to_contain_text("0/1")
                release.set()
                await asyncio.wait_for(finished.wait(), 5)
                await expect(page.locator("#home-title")).to_have_text(prompts[1])
                await expect(page.locator("#home-journey")).not_to_contain_text(prompts[0])
                await page.unroute(f"**/geo-runs/{runs[0].object_id}", hold_first)
                first_read.clear()
                release.clear()
                finished.clear()
                await page.route("**/api/projects/case/metrics", hold_first)
                await page.locator("#collection-existing").select_option(runs[0].object_id)
                await asyncio.wait_for(first_read.wait(), 5)
                await expect(page.get_by_role("button", name="暂停", exact=True)).to_be_hidden()
                await page.locator("#collection-existing").select_option(runs[1].object_id)
                await expect(page.locator("#home-title")).to_have_text(prompts[1])
                release.set()
                await asyncio.wait_for(finished.wait(), 5)
                await expect(page.locator("#snapshot")).to_have_value("")
                await expect(page.locator("#analysis")).to_be_hidden()
            finally:
                release.set()
                await browser.close()

    asyncio.run(check())
