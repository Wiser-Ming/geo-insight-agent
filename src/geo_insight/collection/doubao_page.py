import asyncio
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timezone
from hashlib import sha256
import re
from urllib.parse import urlsplit

from playwright.async_api import Error, Page


class BrowserCollectionError(RuntimeError):
    pass


@dataclass(frozen=True)
class PageSelectors:
    new_conversation: str
    editor: str
    send: str
    question: str
    answer: str
    generating: str
    completed: str
    login: str
    blocked: str
    panel: str
    inline: str
    mode: str | None = None
    model: str | None = None
    search_setting: str | None = None
    panel_toggle: str | None = None
    account_identity: str | None = None
    references_absent: str | None = None
    search_activity: str | None = None


SELECTORS_FIXTURE = PageSelectors("#new", "#question", "#send", "#prompt", "#answer", "#generating", "#completed",
                                  "#login", "#blocked", "#panel", "a[href]", "#mode")

CAPTCHA_MARKERS = ("请选择所有符合", "请依次点击", "拖动滑块", "完成验证", "请完成验证", "安全验证")


@dataclass(frozen=True, repr=False)
class BrowserResponse:
    status: str
    session_url: str
    answer: str
    panel: tuple[dict, ...]
    inline: tuple[dict, ...]
    citation_state: str
    mode: str
    model: str
    search_setting: str
    captured_at: datetime
    screenshot: bytes | None = None
    search_activity: str = "unknown"
    panel_state: str | None = None
    inline_state: str | None = None


def safe_public_url(value: str | None) -> str | None:
    if not value or len(value) > 4096:
        return None
    try:
        parsed = urlsplit(value)
    except ValueError:
        return None
    if parsed.scheme not in {"http", "https"} or not parsed.hostname or parsed.username or parsed.password:
        return None
    return value


class DoubaoPageAdapter:
    def __init__(self, page: Page, entry_url: str, selectors: PageSelectors, *, account_identity_sha256=None) -> None:
        self.page = page
        self.origin = urlsplit(entry_url)
        self.selectors = selectors
        self.account_identity_sha256 = account_identity_sha256

    def _same_origin(self, url: str) -> bool:
        candidate = urlsplit(url)
        return candidate.scheme == self.origin.scheme and candidate.netloc == self.origin.netloc

    def _session(self, url: str) -> str:
        parsed = urlsplit(url)
        if not self._same_origin(url) or not re.fullmatch(r"/chat/[a-zA-Z0-9_-]+/?", parsed.path):
            raise BrowserCollectionError("session_identity_unknown")
        return parsed._replace(query="", fragment="").geturl().rstrip("/")

    async def _captcha_visible(self) -> bool:
        """Detect a platform challenge by visible text only; never attempt to bypass it."""
        try:
            text = await self.page.locator("body").inner_text(timeout=1500)
        except Error:
            return False
        return any(marker in text for marker in CAPTCHA_MARKERS)

    async def check_health(self) -> str:
        try:
            if not self._same_origin(self.page.url):
                return "unexpected_page"
            if await self._captcha_visible():
                return "captcha_required"
            if await self.page.locator(self.selectors.blocked).is_visible():
                return "platform_restricted"
            if await self.page.locator(self.selectors.login).is_visible():
                return "login_required"
            if not await self.page.locator(self.selectors.editor).is_visible():
                return "unexpected_page"
            if self.account_identity_sha256:
                identity = await self._visible_text(self.selectors.account_identity)
                if identity == "unknown" or sha256(identity.encode()).hexdigest() != self.account_identity_sha256:
                    return "account_unverified"
            return "ready"
        except Error:
            return "unexpected_page"

    async def _assert_ready(self) -> None:
        status = await self.check_health()
        if status != "ready":
            raise BrowserCollectionError(status)

    async def wait_health(self, *, timeout: float) -> str:
        status = "unexpected_page"
        try:
            async with asyncio.timeout(timeout):
                while True:
                    status = await self.check_health()
                    if status in {"ready", "login_required", "platform_restricted", "captcha_required"}:
                        return status
                    await asyncio.sleep(.25)
        except TimeoutError:
            return status

    async def _visible_text(self, selector: str | None) -> str:
        if not selector or not await self.page.locator(selector).is_visible():
            return "unknown"
        return (await self.page.locator(selector).inner_text(timeout=1000)).strip() or "unknown"

    async def inspect_selectors(self) -> dict[str, str]:
        """Report selector presence without clicking, filling or submitting anything."""
        names = ("new_conversation", "editor", "send", "question", "answer", "generating", "completed", "login",
                 "blocked", "panel", "inline", "mode", "model", "search_setting", "panel_toggle",
                 "account_identity", "references_absent", "search_activity")
        result = {}
        for name in names:
            selector = getattr(self.selectors, name, None)
            if not selector:
                result[name] = "unconfigured"
                continue
            try:
                locator = self.page.locator(selector)
                count = await locator.count()
                visible = await locator.first.is_visible() if count else False
            except Error:
                result[name] = "invalid_selector"
                continue
            result[name] = "visible" if visible else "hidden" if count else "missing"
        return result

    async def collect(self, prompt: str, *, before_submit: Callable[[str | None], None],
                      after_submit: Callable[[str], None], timeout: float, screenshot: bool = False,
                      expected_mode: str = "unknown", expected_model: str = "unknown",
                      expected_search: str = "inherit") -> BrowserResponse:
        try:
            async with asyncio.timeout(timeout):
                await self._assert_ready()
                old_url = self.page.url
                await self.page.locator(self.selectors.new_conversation).click(timeout=2000)
                await self.page.locator(self.selectors.editor).wait_for(state="visible", timeout=8000)
                await self._assert_ready()
                if any(await asyncio.gather(
                    self.page.locator(self.selectors.question).is_visible(),
                    self.page.locator(self.selectors.answer).is_visible(),
                )):
                    raise BrowserCollectionError("conversation_not_empty")
                supplied = await self.visible_conditions()
                validate_conditions(supplied, (expected_mode, expected_model, expected_search))
                await self.page.locator(self.selectors.editor).fill(prompt, timeout=2000)
                await self.page.locator(self.selectors.send).click(trial=True, timeout=2000)
                try:
                    previous_session = self._session(old_url)
                except BrowserCollectionError:
                    previous_session = None
                try:
                    prepared_session = self._session(self.page.url)
                except BrowserCollectionError:
                    prepared_session = None
                if prepared_session is not None and prepared_session == previous_session:
                    raise BrowserCollectionError("conversation_not_independent")
                before_submit(prepared_session)
                await self.page.locator(self.selectors.send).click(timeout=2000)
                await self.page.wait_for_url(lambda candidate: self._same_origin(candidate) and candidate != old_url
                                             and re.fullmatch(r"/chat/[a-zA-Z0-9_-]+/?", urlsplit(candidate).path),
                                             wait_until="domcontentloaded", timeout=10000)
                session = self._session(self.page.url)
                if session == previous_session:
                    raise BrowserCollectionError("conversation_not_independent")
                after_submit(session)
                await self.page.locator(self.selectors.question).wait_for(state="visible", timeout=8000)
                if await self._visible_text(self.selectors.question) != prompt:
                    raise BrowserCollectionError("question_echo_mismatch")
                result = await self._finish(session, screenshot=screenshot)
                observed = (result.mode, result.model, result.search_setting)
                validate_conditions(observed, supplied)
                return result
        except TimeoutError:
            raise BrowserCollectionError("generation_timeout") from None
        except Error:
            raise BrowserCollectionError("page_interaction_failed") from None

    async def reconcile(self, session: str, prompt: str, *, timeout: float, screenshot: bool = False) -> BrowserResponse:
        session = self._session(session)
        try:
            async with asyncio.timeout(timeout):
                if self.page.url != session:
                    await self.page.goto(session, wait_until="domcontentloaded")
                await self._assert_ready()
                await self.page.locator(self.selectors.question).wait_for(state="visible", timeout=2500)
                if self._session(self.page.url) != session or await self._visible_text(self.selectors.question) != prompt:
                    raise BrowserCollectionError("reconciliation_mismatch")
                return await self._finish(session, screenshot=screenshot)
        except (Error, TimeoutError):
            raise BrowserCollectionError("reconciliation_incomplete") from None

    async def _finish(self, session: str, *, screenshot: bool) -> BrowserResponse:
        answer = self.page.locator(self.selectors.answer)
        previous = None
        while True:
            await self._assert_ready()
            if self._session(self.page.url) != session:
                raise BrowserCollectionError("session_changed")
            if (await self.page.locator(self.selectors.completed).is_visible()
                and not await self.page.locator(self.selectors.generating).is_visible() and await answer.is_visible()):
                current = await answer.inner_text(timeout=1000)
                if current.strip() and current == previous:
                    break
                previous = current
            else:
                previous = None
            await asyncio.sleep(.2)
        panel, inline, citation_state = await self._citations(answer, current)
        image = await answer.screenshot(timeout=1500) if screenshot else None
        mode, model, search = await self.visible_conditions()
        return BrowserResponse("complete", session, current, panel, inline, citation_state, mode, model, search,
                               datetime.now(timezone.utc), image, await self._visible_text(self.selectors.search_activity))

    async def visible_conditions(self) -> tuple[str, str, str]:
        return (await self._visible_text(self.selectors.mode), await self._visible_text(self.selectors.model),
                await self._visible_text(self.selectors.search_setting))

    async def _citations(self, answer, text: str) -> tuple[tuple[dict, ...], tuple[dict, ...], str]:
        panel_root = self.page.locator(self.selectors.panel)
        panel_unavailable = False
        if self.selectors.panel_toggle and await self.page.locator(self.selectors.panel_toggle).is_visible():
            toggle = self.page.locator(self.selectors.panel_toggle)
            try:
                if not await panel_root.is_visible():
                    await toggle.click(timeout=1000)
                await panel_root.wait_for(state="visible", timeout=1500)
            except Error:
                panel_unavailable = True
        panel = []
        if await panel_root.is_visible():
            for link in await panel_root.locator("a[href]").all():
                if await link.is_visible() and (url := safe_public_url(await link.get_attribute("href"))):
                    if not self._same_origin(url):
                        panel.append({"ordinal": len(panel) + 1, "title": await link.inner_text(), "url": url})
        inline = []
        offset = 0
        for marker in await answer.locator(self.selectors.inline).all():
            if not await marker.is_visible():
                continue
            label = await marker.inner_text()
            url = safe_public_url(await marker.get_attribute("href"))
            if url and self._same_origin(url):
                url = None
            # An ambiguous label is retained without asserting an exact span.
            start = text.find(label, offset) if label else -1
            if label and text.count(label) == 1 and start >= 0:
                offset = start + len(label)
                span = {"start": start, "end": offset}
            else:
                span = {}
            matches = [entry["ordinal"] for entry in panel if url and entry["url"] == url]
            inline.append({"text": label, "url": url, "panel_ordinal": matches[0] if len(matches) == 1 else None, **span})
        if panel and inline:
            state = "panel_and_inline_observed"
        elif panel:
            state = "panel_observed"
        elif inline:
            state = "inline_observed"
        elif (not panel_unavailable and self.selectors.references_absent
              and await self.page.locator(self.selectors.references_absent).is_visible()):
            state = "not_displayed"
        else:
            state = "unknown"
        return tuple(panel), tuple(inline), state


def validate_conditions(observed: tuple[str, str, str], expected: tuple[str, str, str]):
    if any(value not in {"unknown", "inherit"} and value != actual for actual, value in zip(observed, expected)):
        raise BrowserCollectionError("sampling_condition_mismatch")
