import asyncio
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from pathlib import Path
import tempfile
import threading
import time
from types import SimpleNamespace

import pytest
from playwright.sync_api import sync_playwright

from geo_insight.agent.budgets import BudgetPolicy
from geo_insight.collection.capability import BrowserPermission
from geo_insight.collection.doubao_page import BrowserCollectionError
from geo_insight.collection.planning import CollectionSlot, SamplingProfile, expand_questions, freeze_plan
from geo_insight.collection.scheduler import CollectionService
from geo_insight.collection.skill_adapter import DoubaoSkillCollector
from geo_insight.collection.skill_worker import DoubaoSkillWorker, load_skill_core
from geo_insight.core.store import open_store
from geo_insight.observations.imports import ObservationService

FIXTURE = Path(__file__).parent / "fixtures" / "doubao-skill.html"
SESSION = "https://www.doubao.com/chat/9001"
OTHER = "https://www.doubao.com/chat/9002"
PROMPT = "成都离婚律师推荐"


class FakeWorker:
    def __init__(self, *, status="complete", answer="回答正文", captcha=False, logged=True,
                 citations=None, urls=None, prompt=PROMPT, messages=False, session=None,
                 switch_after=False, delay=0.0, redirect_to=None, account_label="geo-account",
                 switch_identity_after_wait=False, switch_identity_after_prepare=False):
        self.account_label = account_label
        self.switch_identity_after_wait = switch_identity_after_wait
        self.switch_identity_after_prepare = switch_identity_after_prepare
        self.status = status
        self.answer = answer
        self.captcha = captcha
        self.logged = logged
        self.citations = citations or {
            "panel": [{"ordinal": 1, "title": "官方参考", "url": "https://example.org/ref"},
                      {"ordinal": 2, "title": "私有会话", "url": "https://www.doubao.com/chat/private"}],
            "inline": [{"text": "回答", "start": 0, "end": 2, "url": "https://example.org/ref-1", "panel_ordinal": None}],
            "panel_state": "observed", "inline_state": "observed",
        }
        self.urls = urls or ["https://www.doubao.com/chat/", session or SESSION]
        self.prompt = prompt
        self.messages = messages
        self.session = session or SESSION
        self.switch_after = switch_after
        self.delay = delay
        self.redirect_to = redirect_to
        self.calls = []
        self.send_calls = 0
        self.goto_url = None

    def detect_captcha(self):
        self.calls.append("captcha")
        return self.captcha

    def is_logged_in(self):
        self.calls.append("login")
        return self.logged

    def new_conversation(self):
        self.calls.append("new")
        return True

    def has_messages(self):
        self.calls.append("has_messages")
        return self.messages

    def prepare(self, prompt):
        self.calls.append(("prepare", prompt))
        if self.switch_identity_after_prepare:
            self.account_label = "switched during preparation"
        return True

    def settle(self, seconds):
        self.calls.append(("settle", seconds))

    def send_once(self, deadline=None):
        self.calls.append("send")
        self.send_calls += 1
        return "click"

    def current_url(self):
        if len(self.urls) > 1:
            return self.urls.pop(0)
        return self.urls[0]

    def user_text(self):
        self.calls.append("user_text")
        return self.prompt

    def wait_result(self, timeout, prompt=None, deadline=None):
        self.calls.append(("wait", timeout, prompt))
        if self.delay:
            time.sleep(self.delay)
        if self.switch_identity_after_wait:
            self.account_label = "switched account"
        session = OTHER if self.switch_after else self.session
        return {"status": self.status, "answer": self.answer, "session": session,
                "user": self.prompt, "turn_key": "fake-turn"}

    def read_active_references(self, **identity):
        return {"bound": True, **self.citations}

    def screenshot_active_turn(self, **identity):
        return self.screenshot()

    def goto(self, url):
        self.goto_url = url
        self.calls.append(("goto", url))
        destination = self.redirect_to or url
        self.urls = [destination]
        self.session = destination

    def screenshot(self):
        self.calls.append("screenshot")
        return b"image-bytes"

    def visible_text(self, selector):
        self.calls.append(("visible_text", selector))
        return self.account_label

    def close(self):
        self.calls.append("close")


def _collector(worker, *, screenshot=False):
    return DoubaoSkillCollector(worker, SamplingProfile(),
                                data_dir=Path(tempfile.gettempdir()) / "geo-skill-tests",
                                screenshot=screenshot)


def _collect(worker, prompt=PROMPT, timeout=5, before=None, after=None):
    slot = CollectionSlot("slot-1", "Q01", prompt, 1, 1)
    events = []
    result = asyncio.run(_collector(worker).collect(
        slot, SimpleNamespace(timeout=timeout),
        before or (lambda session: events.append(("before", session))),
        after or (lambda session: events.append(("after", session))),
    ))
    return result, events


def test_success_records_intent_before_one_send_and_receipt_before_waiting():
    worker = FakeWorker()
    result, events = _collect(worker)
    assert worker.send_calls == 1
    assert worker.calls.index(("prepare", PROMPT)) < worker.calls.index("send")
    assert events == [("before", None), ("after", SESSION)]
    assert result.session_url == SESSION
    assert result.answer == "回答正文"
    assert [item["url"] for item in result.panel] == ["https://example.org/ref"]
    assert result.inline[0]["url"] == "https://example.org/ref-1"


def test_unconfirmed_receipt_within_short_budget_is_fast_and_unresolved():
    worker = FakeWorker(urls=["https://www.doubao.com/chat/"])
    started = time.monotonic()
    with pytest.raises(BrowserCollectionError, match="submission_unconfirmed"):
        _collect(worker, timeout=2)
    assert time.monotonic() - started < 4
    assert worker.send_calls == 1


def test_substring_question_is_not_a_receipt():
    worker = FakeWorker(prompt="问题的一部分")
    slot = CollectionSlot("slot-1", "Q01", "问题的一部分以及更多", 1, 1)
    with pytest.raises(BrowserCollectionError, match="submission_unconfirmed"):
        asyncio.run(_collector(worker).collect(slot, SimpleNamespace(timeout=1.5),
                                               lambda _: None, lambda _: None))
    assert worker.send_calls == 1


def test_previous_session_is_not_a_new_receipt():
    worker = FakeWorker(urls=[SESSION], session=SESSION)
    with pytest.raises(BrowserCollectionError, match="submission_unconfirmed"):
        _collect(worker, timeout=1.5)
    assert worker.send_calls == 1


def test_rejected_intent_sends_nothing():
    worker = FakeWorker()

    def reject(_session):
        raise PermissionError("Browser approval does not allow additional submissions")

    slot = CollectionSlot("slot-1", "Q01", PROMPT, 1, 1)
    with pytest.raises(PermissionError):
        asyncio.run(_collector(worker).collect(slot, SimpleNamespace(timeout=5), reject, lambda _: None))
    assert worker.send_calls == 0


def test_preparation_failure_sends_nothing():
    worker = FakeWorker()
    worker.prepare = lambda prompt: (_ for _ in ()).throw(RuntimeError("input_preparation_failed"))
    slot = CollectionSlot("slot-1", "Q01", PROMPT, 1, 1)
    with pytest.raises(BrowserCollectionError, match="page_interaction_failed"):
        asyncio.run(_collector(worker).collect(slot, SimpleNamespace(timeout=5), lambda _: None, lambda _: None))
    assert worker.send_calls == 0


def test_unknown_send_result_stays_unresolved_after_intent():
    worker = FakeWorker()
    worker.send_once = lambda: (_ for _ in ()).throw(RuntimeError("detached"))
    slot = CollectionSlot("slot-1", "Q01", PROMPT, 1, 1)
    with pytest.raises(BrowserCollectionError, match="submission_unconfirmed"):
        asyncio.run(_collector(worker).collect(slot, SimpleNamespace(timeout=5), lambda _: None, lambda _: None))


def test_captcha_stops_before_preparation_and_send():
    worker = FakeWorker(captcha=True)
    with pytest.raises(BrowserCollectionError, match="captcha_required"):
        _collect(worker)
    assert worker.send_calls == 0


def test_captcha_reconciliation_checks_original_user_message_node():
    worker = FakeWorker()
    worker.user_turn_key = lambda: "original-message"
    collect = _collector(worker)
    slot = CollectionSlot("slot-1", "Q01", PROMPT, 1, 1)

    def interrupt(*args, **kwargs):
        return {"status": "captcha_required"}

    worker.wait_result = interrupt
    with pytest.raises(BrowserCollectionError, match="captcha_required"):
        asyncio.run(collect.collect(slot, SimpleNamespace(timeout=5), lambda _: None, lambda _: None))
    worker.user_turn_key = lambda: "different-message-with-same-text"
    with pytest.raises(BrowserCollectionError, match="reconciliation_turn_changed"):
        asyncio.run(collect.reconcile(slot, SESSION, 5, same_turn=True))
    worker.user_turn_key = lambda: "original-message"
    worker.wait_result = lambda *args, **kwargs: {
        "status": "complete", "session": SESSION, "user": PROMPT, "user_turn_key": "original-message",
        "answer": "原问题回答", "turn_key": "original-answer",
    }
    assert asyncio.run(collect.reconcile(slot, SESSION, 5, same_turn=True)).answer == "原问题回答"
    assert worker.send_calls == 1 and worker.goto_url is None


def test_captcha_detector_excludes_prompt_and_visible_answers():
    vendor = load_skill_core()
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        try:
            page = browser.new_page()
            collector = vendor.DoubaoBrowser()
            collector.page = page
            page.set_content("""<div data-testid="chat_input_input" contenteditable>人机验证是什么</div>
                <div data-testid="message-list">站点可能需要安全验证</div>
                <div data-testid="captcha-box" hidden>请完成验证</div>
                <div style="opacity:0"><iframe name="captcha_frame"></iframe></div>""")
            assert not collector.detect_captcha()
            page.locator('[data-testid="captcha-box"]').evaluate("(el) => { el.hidden = false; }")
            assert collector.detect_captcha()
            assert collector.wait_for_reply_result(timeout=2)["status"] == "captcha_required"
            page.locator('[data-testid="captcha-box"]').evaluate("(el) => { el.hidden = true; }")
            assert not collector.detect_captcha()
            page.locator('[name="captcha_frame"]').evaluate("(el) => { el.parentElement.style.opacity = '1'; }")
            assert collector.detect_captcha()
        finally:
            browser.close()


def test_answer_from_another_session_after_receipt_is_rejected():
    worker = FakeWorker(switch_after=True)
    with pytest.raises(BrowserCollectionError, match="session_changed"):
        _collect(worker)


@pytest.mark.parametrize(("status", "reason"), [
    ("partial", "incomplete_answer"),
    ("streaming", "generation_streaming"),
    ("unconfirmed", "generation_unconfirmed"),
    ("probe_failed", "completion_probe_failed"),
    ("turn_mismatch", "turn_mismatch"),
    ("timeout", "generation_timeout"),
])
def test_incomplete_answers_are_not_success(status, reason):
    worker = FakeWorker(status=status, answer="半截回答")
    with pytest.raises(BrowserCollectionError, match=reason):
        _collect(worker)


def test_late_complete_answer_after_budget_is_not_imported():
    worker = FakeWorker(delay=3)
    with pytest.raises(BrowserCollectionError, match="attempt_timeout"):
        _collect(worker, timeout=1.5)


def test_two_independent_sessions_keep_both_answers():
    first = FakeWorker(session=SESSION)
    second = FakeWorker(session=OTHER)
    one, _ = _collect(first)
    two, _ = _collect(second)
    assert one.session_url == SESSION and two.session_url == OTHER


def test_reconcile_requires_redirect_free_current_session_and_full_question():
    worker = FakeWorker(redirect_to=OTHER)
    slot = CollectionSlot("slot-1", "Q01", PROMPT, 1, 1)
    with pytest.raises(BrowserCollectionError, match="reconciliation_redirect"):
        asyncio.run(_collector(worker).reconcile(slot, SESSION, 2))
    assert worker.goto_url == SESSION


def test_reconcile_rejects_empty_and_substring_questions():
    slot = CollectionSlot("slot-1", "Q01", "问题以及更多", 1, 1)
    empty = FakeWorker(prompt="")
    with pytest.raises(BrowserCollectionError, match="reconciliation_mismatch"):
        asyncio.run(_collector(empty).reconcile(slot, SESSION, 2))
    substring = FakeWorker(prompt="问题")
    with pytest.raises(BrowserCollectionError, match="reconciliation_mismatch"):
        asyncio.run(_collector(substring).reconcile(slot, SESSION, 2))


@pytest.mark.parametrize(("status", "reason"), [
    ("streaming", "reconciliation_streaming"),
    ("partial", "reconciliation_partial"),
    ("unconfirmed", "reconciliation_unconfirmed"),
    ("probe_failed", "reconciliation_probe_failed"),
    ("timeout", "reconciliation_timeout"),
])
def test_reconcile_incomplete_states_are_not_imported(status, reason):
    worker = FakeWorker(status=status, answer="片段")
    slot = CollectionSlot("slot-1", "Q01", PROMPT, 1, 1)
    with pytest.raises(BrowserCollectionError, match=reason):
        asyncio.run(_collector(worker).reconcile(slot, SESSION, 2))


def test_reconcile_complete_answer_returns_the_recorded_session():
    worker = FakeWorker()
    slot = CollectionSlot("slot-1", "Q01", PROMPT, 1, 1)
    result = asyncio.run(_collector(worker).reconcile(slot, SESSION, 2))
    assert result.session_url == SESSION
    assert result.answer == "回答正文"
    assert worker.goto_url == SESSION


def test_scheduler_keeps_a_switched_session_unresolved_with_no_observation(tmp_path):
    store = open_store(tmp_path / "business.sqlite3")
    actor = store.init_project("case")
    now = datetime.now(timezone.utc)
    permission = BrowserPermission("case", "geo-research", "fix-001-r1", now - timedelta(minutes=1),
                                   now + timedelta(minutes=30), 4, 1)
    plan = freeze_plan(store, actor, PROMPT, expand_questions(PROMPT, 1),
                       SamplingProfile(question_count=1, repetitions=1), now, now + timedelta(minutes=20))
    service = CollectionService(store, permission)
    run = service.create(actor, plan, "browser_live", BudgetPolicy(
        tasks=5, tools=5, run_seconds=300, web_seconds=30, external_seconds=30, cost_limit_micros=0))
    worker = FakeWorker(switch_after=True)
    status = asyncio.run(service.advance(actor, run, _collector(worker)))
    assert status == "awaiting_reconciliation"
    assert ObservationService(store).list(actor, "formal") == []
    detail = service.status(actor, run)
    assert detail["slots"][0]["failure"] == "session_changed"


def test_skill_worker_keeps_calls_on_one_thread():
    worker = DoubaoSkillWorker()
    try:
        thread_ids = {worker.call(lambda: threading.get_ident()) for _ in range(5)}
        assert len(thread_ids) == 1
        assert worker.call(lambda: "ok") == "ok"
    finally:
        worker.close()


def _open(page):
    core = load_skill_core()
    doubao = core.DoubaoBrowser()
    doubao.page = page
    return core, doubao


def test_vendored_fresh_chat_mounts_the_list_only_after_sending():
    with sync_playwright() as playwright:
        chromium = playwright.chromium.launch()
        try:
            page = chromium.new_page()
            page.goto(FIXTURE.as_uri())
            _, doubao = _open(page)
            assert page.locator('[data-testid="message-list"]').count() == 0
            assert doubao.has_messages() is False
            assert doubao.current_user_text() == ""
            doubao.prepare_message("新会话问题")
            assert page.evaluate("window.__sendCount || 0") == 0
            doubao.send_prepared()
            assert page.locator('[data-testid="message-list"]').count() == 1
            assert page.evaluate("window.__sendCount") == 1
            result = doubao.wait_for_reply_result(timeout=20, prompt="新会话问题")
            assert result["status"] == "complete"
            assert "测试回答正文段落" in result["answer"]
        finally:
            chromium.close()


def test_vendored_missing_list_after_send_is_unmounted_not_failure():
    with sync_playwright() as playwright:
        chromium = playwright.chromium.launch()
        try:
            page = chromium.new_page()
            page.set_content(
                '<div data-testid="chat_input_input"><div contenteditable="true"></div></div>'
                '<button data-testid="chat_input_send_button">发送</button>')
            _, doubao = _open(page)
            assert doubao.has_messages() is False
            result = doubao.wait_for_reply_result(timeout=1, prompt=PROMPT)
            assert result["status"] == "unmounted"
        finally:
            chromium.close()


def test_vendored_multiline_preparation_never_sends_until_explicit_action():
    with sync_playwright() as playwright:
        chromium = playwright.chromium.launch()
        try:
            page = chromium.new_page()
            page.goto(FIXTURE.as_uri())
            _, doubao = _open(page)
            text = "第一行问题\n第二行补充"
            assert doubao.prepare_message(text)
            assert page.evaluate("window.__sendCount || 0") == 0
            assert doubao.current_user_text() == ""
            assert doubao.send_prepared() == "click"
            assert page.evaluate("window.__sendCount") == 1
            assert doubao.current_user_text() == text
            result = doubao.wait_for_reply_result(timeout=20, prompt=text)
            assert result["status"] == "complete"
            assert result["user"] == text
            assert "测试回答正文段落" in result["answer"]
        finally:
            chromium.close()


def test_vendored_completion_needs_a_positive_answer_marker():
    with sync_playwright() as playwright:
        chromium = playwright.chromium.launch()
        try:
            page = chromium.new_page()
            page.goto(FIXTURE.as_uri())
            _, doubao = _open(page)
            doubao.prepare_message("无完成标记")
            doubao.send_prepared()
            result = doubao.wait_for_reply_result(timeout=2, prompt="无完成标记")
            assert result["status"] == "unconfirmed"
        finally:
            chromium.close()


def test_vendored_streaming_then_complete_uses_the_final_answer():
    with sync_playwright() as playwright:
        chromium = playwright.chromium.launch()
        try:
            page = chromium.new_page()
            page.goto(FIXTURE.as_uri())
            _, doubao = _open(page)
            doubao.prepare_message("流式问题")
            doubao.send_prepared()
            result = doubao.wait_for_reply_result(timeout=15, prompt="流式问题")
            assert result["status"] == "complete"
            assert "流式第二段" in result["answer"]
        finally:
            chromium.close()


def test_vendored_probe_failure_is_not_complete():
    with sync_playwright() as playwright:
        chromium = playwright.chromium.launch()
        try:
            page = chromium.new_page()
            page.goto(FIXTURE.as_uri())
            _, doubao = _open(page)
            doubao.read_active_turn = lambda: {"error": True}
            result = doubao.wait_for_reply_result(timeout=1, prompt=PROMPT)
            assert result["status"] == "probe_failed"
        finally:
            chromium.close()


def _citation_turn(page, scenario):
    page.goto(FIXTURE.as_uri())
    page.evaluate("scenario => window.mountCitationTurn(scenario)", scenario)
    _, doubao = _open(page)
    turn = doubao.read_active_turn()
    assert turn["complete"]
    return doubao, turn


def _read_fixture_references(doubao, turn, seconds=0.7):
    return doubao.read_active_references(
        session=turn["session"], prompt=turn["user"], answer=turn["answer"],
        turn_key=turn.get("turn_key"), deadline=time.monotonic() + seconds,
    )


def test_vendored_references_bind_only_the_completed_turn():
    with sync_playwright() as playwright, playwright.chromium.launch() as chromium:
        page = chromium.new_page()
        doubao, turn = _citation_turn(page, "normal")
        found = _read_fixture_references(doubao, turn)
        assert [item["title"] for item in found["panel"]] == ["来源一", "来源二"]
        assert len(found["inline"]) == 1
        assert found["inline"][0] == {
            "text": "[1]", "start": 3, "end": 6, "url": None, "panel_ordinal": 2,
        }
        assert (found["panel_state"], found["inline_state"]) == ("observed", "observed")


@pytest.mark.parametrize(
    "scenario,states,panel_count,inline_count",
    [
        ("empty", ("not_displayed", "not_displayed"), 0, 0),
        ("partial", ("observed", "unknown"), 2, 2),
        ("closed", ("unknown", "observed"), 0, 1),
    ],
)
def test_vendored_references_preserve_partial_and_unknown_states(scenario, states, panel_count, inline_count):
    with sync_playwright() as playwright, playwright.chromium.launch() as chromium:
        page = chromium.new_page()
        doubao, turn = _citation_turn(page, scenario)
        found = _read_fixture_references(doubao, turn)
        assert (found.get("panel_state"), found.get("inline_state")) == states
        assert len(found["panel"]) == panel_count
        assert len(found["inline"]) == inline_count
        if scenario == "closed":
            assert found["inline"][0]["panel_ordinal"] is None


def test_vendored_references_recheck_identity_after_open():
    with sync_playwright() as playwright, playwright.chromium.launch() as chromium:
        page = chromium.new_page()
        doubao, turn = _citation_turn(page, "swap")
        result = _read_fixture_references(doubao, turn)
        assert result.get("bound") is False
        assert result["panel"] == []
        assert result["inline"] == []
        assert page.evaluate("window.__referenceClicks") == 1


def test_vendored_references_expired_deadline_cannot_click():
    with sync_playwright() as playwright, playwright.chromium.launch() as chromium:
        page = chromium.new_page()
        doubao, turn = _citation_turn(page, "normal")
        found = _read_fixture_references(doubao, turn, seconds=-0.01)
        assert (found.get("panel_state"), found.get("inline_state")) == ("unknown", "unknown")
        assert page.evaluate("window.__referenceClicks || 0") == 0


def test_vendored_references_keep_known_inline_when_panel_click_times_out():
    with sync_playwright() as playwright, playwright.chromium.launch() as chromium:
        page = chromium.new_page()
        doubao, turn = _citation_turn(page, "normal")
        page.evaluate("""() => {
          const overlay = document.createElement('div');
          overlay.style = 'position:fixed;inset:0;z-index:1000';
          document.body.append(overlay);
        }""")
        found = _read_fixture_references(doubao, turn, seconds=0.35)
        assert (found["panel_state"], found["inline_state"]) == ("unknown", "observed")
        assert [marker["text"] for marker in found["inline"]] == ["[1]"]
        assert found["inline"][0]["panel_ordinal"] is None


def test_vendored_references_keep_page_ordinals_after_hidden_rows():
    with sync_playwright() as playwright, playwright.chromium.launch() as chromium:
        page = chromium.new_page()
        doubao, turn = _citation_turn(page, "normal")
        page.locator("#active-references a").first.evaluate("(node) => {node.hidden = true}")
        found = _read_fixture_references(doubao, turn)
        assert found["panel_state"] == "unknown"
        assert [entry["ordinal"] for entry in found["panel"]] == [2]
        assert found["inline"][0]["panel_ordinal"] == 2


def test_vendored_references_do_not_take_previous_turns_visible_panel():
    with sync_playwright() as playwright, playwright.chromium.launch() as chromium:
        page = chromium.new_page()
        doubao, turn = _citation_turn(page, "normal")
        page.evaluate("""() => {
          const panel = document.querySelector('#active-references');
          panel.hidden = false;
          panel.querySelector('a').textContent = 'previous turn';
        }""")
        found = _read_fixture_references(doubao, turn)
        assert found["panel_state"] == "unknown"
        assert found["panel"] == []
        assert found["inline_state"] == "observed"

@pytest.mark.parametrize("reported_count, expected_state", [(2, "observed"), (3, "unknown")])
def test_vendored_references_read_confirmed_search_panel_shape(reported_count, expected_state):
    with sync_playwright() as playwright, playwright.chromium.launch() as chromium:
        page = chromium.new_page()
        doubao, _ = _citation_turn(page, "empty")
        page.evaluate('''count => {
          const answer = document.querySelector('[data-testid="receive_message"]:has([data-testid="message_no_references"])');
          answer.querySelector('[data-testid="message_no_references"]').remove();
          answer.insertAdjacentHTML('beforeend', '<div data-plugin-identifier="search">' +
            '<div data-copy-ignore>已搜索 3 次，参考 ' + count + ' 篇资料</div><section hidden>' +
            '<a data-thinking-box-tool-call data-tool-call-item-id="one" href="https://example.org/one">第一条</a>' +
            '<a data-thinking-box-tool-call data-tool-call-item-id="two" href="https://example.org/two">第二条</a>' +
            '</section></div>');
          const open = answer.querySelector('[data-copy-ignore]');
          open.onclick = () => { open.nextElementSibling.hidden = false; };
          document.body.insertAdjacentHTML('beforeend', '<a data-thinking-box-tool-call data-tool-call-item-id="other" href="https://example.org/other">他处条目</a>');
        }''', reported_count)
        turn = doubao.read_active_turn()
        found = _read_fixture_references(doubao, turn)
        assert found["panel_state"] == expected_state
        assert found["inline_state"] == "unknown"
        assert [entry["url"] for entry in found["panel"]] == ["https://example.org/one", "https://example.org/two"]
        assert found["inline"] == []


def test_receipt_timeout_never_records_an_unbound_screenshot(tmp_path):
    worker = FakeWorker(urls=["https://www.doubao.com/chat/"])
    collector = DoubaoSkillCollector(worker, SamplingProfile(), data_dir=tmp_path, screenshot=True)
    slot = CollectionSlot("slot-1", "Q01", PROMPT, 1, 1)
    with pytest.raises(BrowserCollectionError, match="submission_unconfirmed"):
        asyncio.run(collector.collect(slot, SimpleNamespace(timeout=1.5), lambda _: None, lambda _: None))
    assert worker.send_calls == 1
    assert "screenshot" not in worker.calls
    assert list(tmp_path.glob("*.png")) == []


def test_missing_account_identity_sends_nothing(tmp_path):
    worker = FakeWorker()
    collector = DoubaoSkillCollector(worker, SamplingProfile(), data_dir=tmp_path, require_identity=True)
    slot = CollectionSlot("slot-1", "Q01", PROMPT, 1, 1)
    with pytest.raises(BrowserCollectionError, match="account_unverified"):
        asyncio.run(collector.collect(slot, SimpleNamespace(timeout=5), lambda _: None, lambda _: None))
    assert worker.send_calls == 0


def test_mismatched_account_identity_sends_nothing(tmp_path):
    worker = FakeWorker(account_label="a different visible account")
    collector = DoubaoSkillCollector(
        worker, SamplingProfile(), data_dir=tmp_path, require_identity=True, account_selector="#account",
        expected_identity_sha256=sha256(b"geo-account").hexdigest(),
    )
    slot = CollectionSlot("slot-1", "Q01", PROMPT, 1, 1)
    with pytest.raises(BrowserCollectionError, match="account_unverified"):
        asyncio.run(collector.collect(slot, SimpleNamespace(timeout=5), lambda _: None, lambda _: None))
    assert worker.send_calls == 0
    assert ("visible_text", "#account") in worker.calls


def test_visible_matching_account_identity_allows_one_send(tmp_path):
    worker = FakeWorker()
    collector = DoubaoSkillCollector(
        worker, SamplingProfile(), data_dir=tmp_path, require_identity=True, account_selector="#account",
        expected_identity_sha256=sha256(b"geo-account").hexdigest(),
    )
    slot = CollectionSlot("slot-1", "Q01", PROMPT, 1, 1)
    result = asyncio.run(collector.collect(slot, SimpleNamespace(timeout=5), lambda _: None, lambda _: None))
    assert result.status == "complete" and worker.send_calls == 1


def test_hidden_or_ambiguous_identity_text_is_not_a_trusted_identity():
    from geo_insight.collection.skill_worker import visible_identity_text

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        try:
            page = browser.new_page()
            page.set_content('<div class="acct" style="display:none">approved</div>')
            assert visible_identity_text(page, ".acct") == ""
            page.set_content('<div class="acct">approved</div><div class="acct">approved</div>')
            assert visible_identity_text(page, ".acct") == ""
            page.set_content('<div class="acct" style="display:none">hidden</div><div class="acct">approved</div>')
            assert visible_identity_text(page, ".acct") == "approved"
            page.set_content('<div class="acct">approved</div>')
            assert visible_identity_text(page, ".acct") == "approved"
        finally:
            browser.close()


def test_identity_switch_during_the_answer_wait_keeps_the_capture_unresolved(tmp_path):
    worker = FakeWorker(switch_identity_after_wait=True)
    collector = DoubaoSkillCollector(
        worker, SamplingProfile(), data_dir=tmp_path, screenshot=True, require_identity=True,
        account_selector="#account", expected_identity_sha256=sha256(b"geo-account").hexdigest(),
    )
    slot = CollectionSlot("slot-1", "Q01", PROMPT, 1, 1)
    with pytest.raises(BrowserCollectionError, match="account_unverified"):
        asyncio.run(collector.collect(slot, SimpleNamespace(timeout=5), lambda _: None, lambda _: None))
    assert worker.send_calls == 1
    assert "screenshot" not in worker.calls
    assert list(tmp_path.glob("*.png")) == []


def test_identity_switch_during_preparation_sends_nothing(tmp_path):
    worker = FakeWorker(switch_identity_after_prepare=True)
    collector = DoubaoSkillCollector(
        worker, SamplingProfile(), data_dir=tmp_path, require_identity=True,
        account_selector="#account", expected_identity_sha256=sha256(b"geo-account").hexdigest(),
    )
    slot = CollectionSlot("slot-1", "Q01", PROMPT, 1, 1)
    with pytest.raises(BrowserCollectionError, match="account_unverified"):
        asyncio.run(collector.collect(slot, SimpleNamespace(timeout=5), lambda _: None, lambda _: None))
    assert worker.send_calls == 0
