import asyncio
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import socket
from threading import Event
from types import SimpleNamespace

from playwright.async_api import async_playwright, expect
import pytest
import uvicorn

from geo_insight.agent.budgets import BudgetPolicy
from geo_insight.casework.questions import Question
from geo_insight.collection import planning
from geo_insight.collection.doubao_page import BrowserCollectionError
from geo_insight.collection.scheduler import CollectionService
from geo_insight.core.access import Ref
from geo_insight.web.app import create_app
from geo_insight.web.deps import WebSettings
from test_collection_approval import FakeCollector, PROMPT, _permission, _slot
from test_imports import project  # noqa: F401


def test_captcha_handoff_waits_for_confirmation_and_checks_the_same_browser():
    from geo_insight.collection.verification import CaptchaHandoff

    async def scenario():
        handoff = CaptchaHandoff()
        blocked = True
        checks = 0
        focused = 0

        async def focus():
            nonlocal focused
            focused += 1

        async def check():
            nonlocal checks
            checks += 1
            if blocked:
                raise BrowserCollectionError("captcha_required")

        task = asyncio.create_task(handoff.wait(focus, check, lambda: True, interval=0.001))
        try:
            await asyncio.sleep(0.005)
            assert handoff.state == "awaiting_input" and checks == 0 and focused == 1
            assert handoff.confirm() and not handoff.confirm()
            await asyncio.sleep(0.005)
            assert handoff.state == "captcha_required" and not task.done()
            blocked = False
            await asyncio.sleep(0.005)
            assert checks == 1 and not task.done()
            assert handoff.confirm()
            assert await asyncio.wait_for(task, timeout=1)
            assert checks == 2 and handoff.state is None
        finally:
            if not task.done():
                task.cancel()

    asyncio.run(scenario())


def test_captcha_handoff_releases_window_reference_after_user_closes_page():
    from geo_insight.collection.verification import CaptchaHandoff

    async def scenario():
        handoff = CaptchaHandoff()
        opened = True

        async def focus():
            pass

        async def check():
            raise AssertionError("A closed page cannot be verified")

        async def is_open():
            return opened

        task = asyncio.create_task(handoff.wait(focus, check, lambda: True, is_open=is_open, interval=0.001))
        await asyncio.sleep(0)
        assert handoff.state == "awaiting_input"
        opened = False
        assert not await asyncio.wait_for(task, timeout=1)
        assert handoff.state is None and not handoff.confirm()

    asyncio.run(scenario())


def test_captcha_before_submit_cannot_resume_through_generic_control(project):
    store, actor, _ = project
    now = datetime.now(timezone.utc)
    permission = _permission(now, slots=2)
    service = CollectionService(store, permission)
    plan = planning.freeze_plan(store, actor, PROMPT, [Question("Q01", PROMPT, "recommendation", "研究")],
                                planning.SamplingProfile(question_count=1, repetitions=1),
                                now - timedelta(seconds=1), now + timedelta(minutes=5))
    run = service.create(actor, plan, "browser_live", BudgetPolicy(cost_limit_micros=0))

    def needs_captcha():
        raise BrowserCollectionError("captcha_required")

    collector = FakeCollector(on_before=needs_captcha)
    assert asyncio.run(service.advance(actor, run, collector)) == "awaiting_operator"
    assert collector.sends == 0
    service.control(actor, run, "resume")
    assert _slot(store, actor, run)["state"] == "awaiting_operator"
    assert service.confirm_captcha(actor, run) == "retryable"
    collector.on_before = None
    assert asyncio.run(service.advance(actor, run, collector)) == "imported"
    assert collector.sends == 1


@pytest.mark.parametrize("lost_anchor", [False, True])
def test_captcha_after_submit_requires_verified_handoff_to_reconcile_bound_session(project, lost_anchor):
    store, actor, _ = project
    now = datetime.now(timezone.utc)
    permission = _permission(now, slots=2)
    service = CollectionService(store, permission)
    plan = planning.freeze_plan(store, actor, PROMPT, [Question("Q01", PROMPT, "recommendation", "研究")],
                                planning.SamplingProfile(question_count=1, repetitions=1),
                                now - timedelta(seconds=1), now + timedelta(minutes=5))
    run = service.create(actor, plan, "browser_live", BudgetPolicy(cost_limit_micros=0))

    class InterruptedCollector(FakeCollector):
        async def collect(self, slot, ticket, before_submit, after_submit):
            before_submit(None)
            self.sends += 1
            after_submit("https://www.doubao.com/chat/88778")
            raise BrowserCollectionError("captcha_required")

        async def reconcile(self, slot, session, timeout, *, same_turn):
            assert same_turn
            if lost_anchor:
                raise BrowserCollectionError("reconciliation_turn_changed")
            return await super().reconcile(slot, session, timeout)

    collector = InterruptedCollector()
    assert asyncio.run(service.advance(actor, run, collector)) == "awaiting_reconciliation"
    assert _slot(store, actor, run)["intent_at"]
    assert asyncio.run(service.reconcile(actor, run, collector)) == "awaiting_reconciliation"
    service.control(actor, run, "pause")
    assert asyncio.run(service.reconcile(actor, run, collector, captcha_verified=True)) == "awaiting_reconciliation"
    service.control(actor, run, "resume")
    assert service.confirm_captcha(actor, run) == "awaiting_reconciliation"
    outcome = asyncio.run(service.reconcile(actor, run, collector, captcha_verified=True))
    if lost_anchor:
        assert outcome == "awaiting_reconciliation"
        with pytest.raises(ValueError):
            service.confirm_captcha(actor, run)
        service.close_unbound_slot(actor, run)
        slot = _slot(store, actor, run)
        assert slot["state"] == "failed" and slot["intent_at"] and slot["session_key"]
    else:
        assert outcome == "imported"
        assert _slot(store, actor, run)["state"] == "imported"
    assert collector.sends == 1


def test_workbench_holds_controlled_browser_until_manual_mouse_and_text_confirmation(project, monkeypatch):
    from geo_insight.collection import skill_adapter
    from geo_insight.web import geo_runs

    store, actor, _ = project
    now = datetime.now(timezone.utc)
    permission = replace(_permission(now, slots=2), account_identity_sha256=sha256(b"account").hexdigest())
    service = CollectionService(store, permission)
    plan = planning.freeze_plan(store, actor, PROMPT, [Question("Q01", PROMPT, "recommendation", "研究")],
                                planning.SamplingProfile(question_count=1, repetitions=1),
                                now - timedelta(seconds=1), now + timedelta(minutes=5))
    run = service.create(actor, plan, "browser_live", BudgetPolicy(cost_limit_micros=0))
    cleared = Event()
    closed = Event()
    focused_again = Event()
    monkeypatch.setattr(geo_runs, "read_browser_settings",
                        lambda _: (permission, SimpleNamespace(account_identity="#account")))

    async def scenario():
        loop = asyncio.get_running_loop()
        async with async_playwright() as playwright:
            browser = await playwright.chromium.launch(headless=False)
            challenge = await browser.new_page(no_viewport=True)
            await challenge.set_content("""<iframe title="本地测试滑块" style="width: 400px; height: 120px"
                srcdoc='<input id="challenge" type="range" value="0" style="width: 260px"
                oninput="if(this.value >= 85) document.body.dataset.verified = 1;">'></iframe>""")

            def press_health_gate():
                if not cleared.is_set():
                    raise BrowserCollectionError("captcha_required")

            class ControlledCollector(FakeCollector):
                focuses = 0

                async def focus_browser(self):
                    await asyncio.wrap_future(asyncio.run_coroutine_threadsafe(challenge.bring_to_front(), loop))
                    self.focuses += 1
                    if self.focuses >= 2:
                        focused_again.set()

                async def check_browser_ready(self):
                    press_health_gate()

                async def browser_is_open(self):
                    return not challenge.is_closed()

            collector = ControlledCollector(on_before=press_health_gate)

            class ControlledSession:
                def __init__(self, *args, **kwargs):
                    pass

                async def __aenter__(self):
                    return collector

                async def __aexit__(self, *args):
                    closed.set()

            monkeypatch.setattr(skill_adapter, "SkillBrowserSession", ControlledSession)
            with socket.socket() as listener:
                listener.bind(("127.0.0.1", 0))
                origin = f"http://127.0.0.1:{listener.getsockname()[1]}"
                app = create_app(WebSettings(store.path.parent, origin, actor.project_id), store, run_worker=True)
                server = uvicorn.Server(uvicorn.Config(app, log_level="warning", ws="none", timeout_graceful_shutdown=4))
                serving = asyncio.create_task(server.serve(sockets=[listener]))
                try:
                    async with asyncio.timeout(10):
                        while not server.started:
                            await asyncio.sleep(0.02)
                    page = await browser.new_page()
                    await page.goto(f"{origin}/?run={run.object_id}")
                    fields = page.locator("#captcha-confirm-form")
                    await expect(fields).to_be_visible()
                    assert collector.sends == 0 and not closed.is_set()
                    await page.locator("#captcha-confirm-text").fill("已验证")
                    await page.locator("#captcha-confirm-button").click()
                    await expect(page.locator("#captcha-instructions")).to_contain_text("豆包仍显示验证码")
                    assert collector.sends == 0 and not closed.is_set()
                    await page.get_by_role("button", name="切换到豆包验证窗口").click(timeout=5000)
                    assert await asyncio.to_thread(focused_again.wait, 3)
                    slider_frame = challenge.frame_locator("iframe")
                    slider = await slider_frame.locator("#challenge").bounding_box()
                    start = slider["x"] + 9
                    y = slider["y"] + slider["height"] / 2
                    await challenge.mouse.move(start, y)
                    await challenge.mouse.down()
                    try:
                        await challenge.mouse.move(slider["x"] + slider["width"] - 10, y, steps=12)
                    finally:
                        await challenge.mouse.up()
                    await expect(slider_frame.locator("body")).to_have_attribute("data-verified", "1")
                    cleared.set()
                    assert collector.sends == 0
                    await page.bring_to_front()
                    await page.locator("#captcha-confirm-text").fill("已验证")
                    await page.locator("#captcha-confirm-button").click()
                    await expect(page.locator("#collection-progress")).to_contain_text("已入库 1/1 条", timeout=15000)
                    await expect(page.locator("#captcha-handoff")).to_be_hidden()
                    assert collector.sends == 1
                finally:
                    cleared.set()
                    server.should_exit = True
                    await asyncio.wait_for(serving, 10)
                    await browser.close()

    asyncio.run(scenario())
    assert service.status(actor, Ref(actor.project_id, "run", run.object_id, 1))["slots"][0]["state"] == "imported"


def test_workbench_explains_unconfirmed_submission_above_pending_questions(project, monkeypatch):
    from geo_insight.web import geo_runs

    store, actor, _ = project
    now = datetime.now(timezone.utc)
    permission = _permission(now, slots=2)
    monkeypatch.setattr(geo_runs, "read_browser_settings",
                        lambda _: (permission, SimpleNamespace(account_identity="#account")))
    service = CollectionService(store, permission)
    plan = planning.freeze_plan(store, actor, PROMPT, [Question("Q01", PROMPT, "recommendation", "研究")],
                                planning.SamplingProfile(question_count=1, repetitions=2),
                                now - timedelta(seconds=1), now + timedelta(minutes=5))
    run = service.create(actor, plan, "browser_live", BudgetPolicy(cost_limit_micros=0))

    class UnboundCaptchaCollector(FakeCollector):
        async def collect(self, slot, ticket, before_submit, after_submit):
            before_submit(None)
            self.sends += 1
            raise BrowserCollectionError("captcha_required")

    async def scenario():
        collector = UnboundCaptchaCollector()
        assert await service.advance(actor, run, collector) == "awaiting_reconciliation"
        assert service.confirm_captcha(actor, run) == "awaiting_reconciliation"
        service.record_outcome(actor, run, "awaiting_reconciliation")
        assert collector.sends == 1 and not _slot(store, actor, run)["private_session"]

        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            origin = f"http://127.0.0.1:{listener.getsockname()[1]}"
            app = create_app(WebSettings(store.path.parent, origin, actor.project_id), store)
            server = uvicorn.Server(uvicorn.Config(app, log_level="warning", ws="none", timeout_graceful_shutdown=4))
            serving = asyncio.create_task(server.serve(sockets=[listener]))
            try:
                async with asyncio.timeout(10):
                    while not server.started:
                        await asyncio.sleep(0.02)
                async with async_playwright() as playwright:
                    browser = await playwright.chromium.launch(headless=True)
                    page = await browser.new_page()
                    await page.goto(f"{origin}/?run={run.object_id}")
                    await expect(page.locator("#collection-progress")).to_contain_text("已入库 0/2 条")
                    notice = page.locator("#collection-hold")
                    await expect(notice).to_contain_text("缺少可核对的豆包会话回执")
                    await expect(page.locator("#captcha-handoff")).to_be_hidden()
                    proceed = notice.get_by_role("button", name="保留未决记录并继续")
                    await expect(proceed).to_be_enabled()
                    assert (await notice.evaluate(
                        "(element) => element.compareDocumentPosition(document.querySelector('#collection-slots'))"
                    )) & 4
                    await page.clock.set_fixed_time(now + timedelta(minutes=6))
                    await page.reload()
                    await expect(notice).to_contain_text("本次采样窗口已结束")
                    await expect(proceed).to_be_hidden()
                    await browser.close()
            finally:
                server.should_exit = True
                await asyncio.wait_for(serving, 10)

    asyncio.run(scenario())
