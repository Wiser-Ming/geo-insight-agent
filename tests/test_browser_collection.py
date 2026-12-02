import asyncio
import json
from dataclasses import replace
from hashlib import sha256
from datetime import datetime, timedelta, timezone
from pathlib import Path

from playwright.async_api import async_playwright
import pytest

from test_bootstrap import implementation


FIXTURE = Path(__file__).parent / "fixtures" / "browser-collection.html"
BASE = "http://127.0.0.1:18004/"


def test_browser_observes_completion_and_structured_visible_citations():
    browser = implementation("collection.doubao_page")

    async def collect():
        async with async_playwright() as playwright:
            chromium = await playwright.chromium.launch()
            try:
                page = await chromium.new_page()
                await page.route(BASE + "**", lambda route: route.fulfill(path=FIXTURE, content_type="text/html"))
                await page.goto(BASE)
                adapter = browser.DoubaoPageAdapter(page, BASE, browser.SELECTORS_FIXTURE)
                sessions = []
                for question in ("Test question A", "Test question B"):
                    calls = []
                    result = await adapter.collect(question, before_submit=lambda session: calls.append(session),
                                                   after_submit=lambda url: calls.append(url), timeout=4)
                    assert calls == [result.session_url, result.session_url]
                    assert result.status == "complete"
                    assert result.answer.startswith("Initial fragment.")
                    assert "complete conclusion" in result.answer
                    assert result.panel[0]["url"] == "https://evidence.example/case"
                    marker = result.inline[0]
                    assert marker["panel_ordinal"] == 1 and "[1]" in result.answer[marker["start"]:marker["end"]]
                    sessions.append(result.session_url)
                assert len(set(sessions)) == 2
            finally:
                await chromium.close()

    asyncio.run(collect())


def test_login_loss_and_incomplete_answer_do_not_count_as_success():
    browser = implementation("collection.doubao_page")

    async def exercise():
        async with async_playwright() as playwright:
            chromium = await playwright.chromium.launch()
            try:
                page = await chromium.new_page()
                await page.route(BASE + "**", lambda route: route.fulfill(path=FIXTURE, content_type="text/html"))
                await page.goto(BASE)
                adapter = browser.DoubaoPageAdapter(page, BASE, browser.SELECTORS_FIXTURE)
                await page.locator("#login").evaluate("(element) => element.hidden = false")
                with pytest.raises(browser.BrowserCollectionError, match="login_required"):
                    await adapter.collect("This will not submit", before_submit=lambda _: pytest.fail("Unexpected send"),
                                          after_submit=lambda _: pytest.fail("Unexpected send"), timeout=2)
                await page.locator("#login").evaluate("(element) => element.hidden = true")
                submitted = []
                with pytest.raises(browser.BrowserCollectionError, match="generation_timeout"):
                    await adapter.collect("slow", before_submit=lambda _: None, after_submit=submitted.append, timeout=.75)
                assert len(submitted) == 1
            finally:
                await chromium.close()

    asyncio.run(exercise())


def test_browser_manager_runs_fixture_with_project_owned_profile(tmp_path):
    browser = implementation("collection.browser")
    manager = browser.BrowserManager(tmp_path, "case", fixture=FIXTURE)

    async def exercise():
        async with manager.open("fixture", permission=None) as (page, adapter):
            assert await adapter.check_health() == "ready"
            assert not await page.locator("#answer").is_visible()
        assert (tmp_path / "browser" / "case").is_dir()
        capability = implementation("collection.capability")
        with pytest.raises(PermissionError):
            capability.check_browser_permission("browser_live", "case", None, datetime.now(timezone.utc),
                                                planned_slots=1)

    asyncio.run(exercise())


def test_visible_account_setting_drift_and_unknown_citation_dom(tmp_path):
    browser = implementation("collection.browser")
    adapter_module = implementation("collection.doubao_page")
    manager = browser.BrowserManager(tmp_path, "case", fixture=FIXTURE)

    async def exercise():
        async with manager.open("fixture", permission=None) as (page, _):
            selectors = replace(adapter_module.SELECTORS_FIXTURE, account_identity="#mode", panel="#missing", inline=".absent")
            wrong = adapter_module.DoubaoPageAdapter(page, BASE, selectors, account_identity_sha256="a" * 64)
            assert await wrong.check_health() == "account_unverified"
            right = adapter_module.DoubaoPageAdapter(page, BASE, selectors,
                                                       account_identity_sha256=sha256(b"Fast").hexdigest())
            assert await right.check_health() == "ready"
            actual = await right.collect("Local test", before_submit=lambda _: None, after_submit=lambda _: None, timeout=5)
            assert actual.citation_state == "unknown"
            await page.locator("#compose").evaluate("element => element.addEventListener('submit', () => document.querySelector('#mode').textContent = 'Changed')")
            unbound = adapter_module.DoubaoPageAdapter(page, BASE, selectors)
            with pytest.raises(adapter_module.BrowserCollectionError, match="sampling_condition_mismatch"):
                await unbound.collect("Mode changes", before_submit=lambda _: None, after_submit=lambda _: None, timeout=5,
                                      expected_mode="Fast")

    asyncio.run(exercise())


def test_panel_unavailable_does_not_discard_visible_inline_citation(tmp_path):
    browser = implementation("collection.browser")
    page_module = implementation("collection.doubao_page")
    manager = browser.BrowserManager(tmp_path, "case", fixture=FIXTURE)

    async def exercise():
        async with manager.open("fixture", permission=None) as (page, _):
            selectors = replace(page_module.SELECTORS_FIXTURE, panel="#missing-panel", panel_toggle="#completed")
            adapter = page_module.DoubaoPageAdapter(page, BASE, selectors)
            result = await adapter.collect("Source test", before_submit=lambda _: None, after_submit=lambda _: None,
                                           timeout=6)
            assert result.citation_state == "inline_observed"
            assert result.panel == ()
            assert result.inline[0]["url"] == "https://evidence.example/case"

    asyncio.run(exercise())


def test_prepare_and_live_use_the_same_dedicated_account_profile(tmp_path):
    browser = implementation("collection.browser")
    capability = implementation("collection.capability")
    manager = browser.BrowserManager(tmp_path, "case")
    prepared = manager.account_profile("research-account")
    other = manager.account_profile("different-account")
    now = datetime.now(timezone.utc)
    grant = capability.BrowserPermission("case", "research-account", "documented",
                                         now - timedelta(minutes=1), now + timedelta(minutes=1), 10, 4,
                                         account_identity_sha256="a" * 64)
    assert prepared == manager.account_profile(grant.account_alias, grant.account_identity_sha256)
    assert prepared != other
    assert prepared.is_relative_to(tmp_path / "browser" / "case")


def test_preflight_inspects_selectors_without_submitting():
    browser = implementation("collection.doubao_page")

    async def inspect():
        async with async_playwright() as playwright:
            chromium = await playwright.chromium.launch()
            try:
                page = await chromium.new_page()
                await page.route(BASE + "**", lambda route: route.fulfill(path=FIXTURE, content_type="text/html"))
                await page.goto(BASE)
                adapter = browser.DoubaoPageAdapter(page, BASE, browser.SELECTORS_FIXTURE)
                state = await adapter.inspect_selectors()
                assert state["editor"] == "visible" and state["send"] == "visible" and state["mode"] == "visible"
                assert state["question"] == "hidden" and state["panel"] == "hidden" and state["answer"] == "hidden"
                assert state["inline"] == "hidden"
                assert state["account_identity"] == "unconfigured"
                assert await adapter.check_health() == "ready"
                assert await page.locator("#prompt").is_hidden()
                assert page.url == BASE
            finally:
                await chromium.close()

    asyncio.run(inspect())


def test_skill_probe_reports_control_state_without_private_text():
    commands = implementation("collection.commands")

    class Worker:
        def __init__(self, page):
            self.page = page

        def evaluate(self, script):
            return self.page.evaluate(script)

    from playwright.sync_api import sync_playwright

    with sync_playwright() as playwright:
        chromium = playwright.chromium.launch()
        try:
            page = chromium.new_page()
            page.goto((Path(__file__).parent / "fixtures" / "doubao-skill.html").as_uri())
            state = commands._skill_probe(Worker(page))
            assert state["editor"] == "visible" and state["send"] == "visible"
            assert state["new_conversation"] == "visible" and state["references"] == "visible"
            assert state["answer"] == "missing" and state["captcha"] == "missing"
            assert "login" not in json.dumps(state, ensure_ascii=False)
        finally:
            chromium.close()


def test_captcha_text_requires_manual_handling():
    browser = implementation("collection.doubao_page")

    async def exercise():
        async with async_playwright() as playwright:
            chromium = await playwright.chromium.launch()
            try:
                page = await chromium.new_page()
                await page.route(BASE + "**", lambda route: route.fulfill(path=FIXTURE, content_type="text/html"))
                await page.goto(BASE)
                adapter = browser.DoubaoPageAdapter(page, BASE, browser.SELECTORS_FIXTURE)
                assert await adapter.check_health() == "ready"
                await page.locator("#login").evaluate(
                    "(element) => { element.hidden = false; "
                    "element.textContent = '请选择所有符合上文描述的图片'; }")
                assert await adapter.check_health() == "captcha_required"
                with pytest.raises(browser.BrowserCollectionError, match="captcha_required"):
                    await adapter._assert_ready()
            finally:
                await chromium.close()

    asyncio.run(exercise())
