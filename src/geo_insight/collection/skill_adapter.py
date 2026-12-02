"""Adapter from the GEO collection contract to the vendored doubao-playwright-skill module.

Only this adapter (and its worker) may touch the third-party ``DoubaoBrowser``.
The rest of the application keeps using :class:`ObservationCollector` and
:class:`BrowserResponse` exactly as before.
"""

import asyncio
from dataclasses import replace
from datetime import datetime, timezone
from hashlib import sha256
import json
from pathlib import Path
import re
import time
from urllib.parse import urldefrag, urlsplit

from geo_insight.collection.doubao_page import BrowserCollectionError, BrowserResponse
from geo_insight.collection.planning import CollectionSlot, SamplingProfile
from geo_insight.collection.profile_lock import ProfileLock, ProfileLockError
from geo_insight.collection.skill_worker import BrowserLifecycleError, DoubaoSkillWorker
from geo_insight.security.redaction import is_public_reference_target

SESSION_URL = re.compile(r"https://www\.doubao\.com/chat/[A-Za-z0-9_-]+/?$")
CANONICAL_SESSION = re.compile(r"https://www\.doubao\.com/chat/\d+/?$")

def _normalize_prompt(value: str) -> str:
    """Full-match comparison: normalize line endings and outer whitespace only."""
    return (value or "").replace("\r\n", "\n").replace("\r", "\n").strip()


def skill_data_dir(store) -> Path:
    """Private directory for the vendored profile; never inside the package tree."""
    return (store.path.parent / "doubao-skill").resolve()


class DoubaoSkillCollector:
    """ObservationCollector implementation backed by the vendored skill module."""

    source_type = "consumer_web"
    implementation = "doubao-playwright-skill@c106ee9e139f7e1b4122b15e7a8a495c0886d784"

    def __init__(self, worker: DoubaoSkillWorker, profile: SamplingProfile, *, data_dir: Path,
                 channel: str | None = None, screenshot: bool = False,
                 profile_dir: Path | None = None, account_selector: str | None = None,
                 expected_identity_sha256: str | None = None, require_identity: bool = False) -> None:
        self.worker = worker
        self.profile = profile
        self.data_dir = data_dir
        self.channel = channel
        self.screenshot = screenshot
        self.profile_dir = profile_dir
        self.account_selector = account_selector
        self.expected_identity_sha256 = expected_identity_sha256
        self.require_identity = require_identity
        self._submitted_turn: tuple[str, str, str] | None = None

    async def start(self) -> None:
        await asyncio.to_thread(self.worker.launch, data_dir=self.data_dir, channel=self.channel,
                                headless=False, profile_dir=self.profile_dir)

    async def close(self) -> None:
        await asyncio.to_thread(self.worker.close)

    async def focus_browser(self) -> None:
        try:
            await asyncio.to_thread(self.worker.focus_page)
        except Exception as error:
            self._log_failure(error)
            raise BrowserCollectionError("browser_focus_unavailable") from error

    async def check_browser_ready(self) -> None:
        if not await self.browser_is_open():
            raise BrowserCollectionError("browser_unavailable")
        url = urlsplit(await asyncio.to_thread(self.worker.current_url))
        if url.scheme != "https" or url.netloc.lower() != "www.doubao.com":
            raise BrowserCollectionError("unexpected_page")
        await asyncio.to_thread(self._health)

    async def browser_is_open(self) -> bool:
        try:
            return await asyncio.to_thread(self.worker.page_is_open)
        except (RuntimeError, TimeoutError):
            return False

    async def collect(self, slot: CollectionSlot, ticket, before_submit, after_submit) -> BrowserResponse:
        deadline = getattr(ticket, "deadline", None)
        if deadline is None:
            deadline = time.monotonic() + ticket.timeout
        try:
            return await asyncio.to_thread(self._collect, slot, deadline, before_submit, after_submit)
        except BrowserCollectionError:
            raise
        except PermissionError:
            raise
        except Exception as error:
            self._log_failure(error)
            if self.worker.detect_captcha():
                raise BrowserCollectionError("captcha_required") from error
            raise BrowserCollectionError("page_interaction_failed") from error

    async def reconcile(self, slot: CollectionSlot, private_session: str, timeout: float, *,
                        expected_answer_sha256: str | None = None, same_turn: bool = False) -> BrowserResponse:
        try:
            return await asyncio.to_thread(self._reconcile, slot, private_session, timeout, expected_answer_sha256,
                                           same_turn)
        except BrowserCollectionError:
            raise
        except PermissionError:
            raise
        except Exception as error:
            self._log_failure(error)
            raise BrowserCollectionError("page_interaction_failed") from error

    def _log_failure(self, error: BaseException) -> None:
        """Record only the exception type locally; never the page URL or prompt."""
        try:
            self.data_dir.mkdir(parents=True, exist_ok=True)
            with (self.data_dir / "adapter-errors.log").open("a", encoding="utf-8") as stream:
                stream.write(f"{datetime.now(timezone.utc).isoformat()}\t{type(error).__name__}\n")
        except OSError:
            pass

    def _health(self) -> None:
        if self.worker.detect_captcha():
            raise BrowserCollectionError("captcha_required")
        if not self.worker.is_logged_in():
            raise BrowserCollectionError("login_required")
        if self.require_identity:
            self._require_identity()

    def _require_identity(self) -> None:
        """Compare the visible account label with the approval digest before any submission."""
        if not self.account_selector or not self.expected_identity_sha256:
            raise BrowserCollectionError("account_unverified")
        try:
            label = self.worker.visible_text(self.account_selector)
        except Exception:
            raise BrowserCollectionError("account_unverified") from None
        if not label or sha256(label.encode("utf-8")).hexdigest() != self.expected_identity_sha256:
            raise BrowserCollectionError("account_unverified")

    def _collect(self, slot: CollectionSlot, deadline: float, before_submit, after_submit) -> BrowserResponse:
        self._health()
        self._submitted_turn = None
        previous = _normalize_session(self.worker.current_url())
        self._require_time(deadline)
        if not self.worker.new_conversation():
            self._health()
            raise BrowserCollectionError("conversation_not_independent")
        if self.worker.has_messages():
            self._health()
            raise BrowserCollectionError("conversation_not_empty")
        self.worker.settle(1.2)
        self.worker.prepare(slot.prompt)
        self._health()
        self._require_time(deadline)
        before_submit(None)
        self._require_time(deadline)
        if self.require_identity:
            # Last identity check at the actual send boundary: a switch during preparation means
            # zero further sends.
            self._require_identity()
        if self.worker.detect_captcha():
            raise BrowserCollectionError("captcha_required")
        self._require_time(deadline)
        try:
            self.worker.send_once(deadline)
        except Exception as error:
            self._log_failure(error)
            if self.worker.detect_captcha():
                raise BrowserCollectionError("captcha_required") from error
            raise BrowserCollectionError("submission_unconfirmed") from error
        session = self._confirm_receipt(slot.prompt, previous, deadline)
        after_submit(session)
        key_reader = getattr(self.worker, "user_turn_key", None)
        if key_reader and (key := key_reader()):
            self._submitted_turn = (slot.slot_id, session, key)
        self._require_time(deadline)
        try:
            result = self.worker.wait_result(self._remaining(deadline), prompt=slot.prompt, deadline=deadline)
        except TimeoutError:
            if self.worker.detect_captcha():
                raise BrowserCollectionError("captcha_required") from None
            raise BrowserCollectionError("attempt_timeout") from None
        if result.get("status") == "captcha_required":
            raise BrowserCollectionError("captcha_required")
        if time.monotonic() > deadline:
            raise BrowserCollectionError("attempt_timeout")
        if _normalize_session(result.get("session", "")) != session:
            raise BrowserCollectionError("session_changed")
        if _normalize_prompt(result.get("user", "")) != _normalize_prompt(slot.prompt):
            raise BrowserCollectionError("turn_mismatch")
        status = result.get("status")
        if status == "timeout":
            raise BrowserCollectionError("generation_timeout")
        if status == "streaming":
            raise BrowserCollectionError("generation_streaming")
        if status == "unconfirmed":
            raise BrowserCollectionError("generation_unconfirmed")
        if status == "probe_failed":
            raise BrowserCollectionError("completion_probe_failed")
        if status == "unmounted":
            raise BrowserCollectionError("conversation_unmounted")
        if status == "turn_mismatch":
            raise BrowserCollectionError("turn_mismatch")
        if status != "complete":
            raise BrowserCollectionError("incomplete_answer")
        answer = (result.get("answer") or "").strip()
        if not answer:
            raise BrowserCollectionError("empty_answer")
        return self._response(session, result, deadline)

    def _reconcile(self, slot: CollectionSlot, private_session: str, timeout: float,
                   expected_answer_sha256: str | None = None, same_turn: bool = False) -> BrowserResponse:
        if not SESSION_URL.fullmatch(private_session):
            raise BrowserCollectionError("session_identity_unknown")
        deadline = time.monotonic() + timeout
        self._health()
        current = _normalize_session(self.worker.current_url())
        if same_turn:
            key = self.worker.user_turn_key()
            if not key or current != private_session or self._submitted_turn != (slot.slot_id, private_session, key):
                raise BrowserCollectionError("reconciliation_turn_changed")
        elif current != _normalize_session(private_session):
            self.worker.goto(private_session)
        self._require_time(deadline)
        if _normalize_session(self.worker.current_url()) != _normalize_session(private_session):
            raise BrowserCollectionError("reconciliation_redirect")
        self._health()
        if not self._await_prompt(slot.prompt, deadline):
            raise BrowserCollectionError("reconciliation_mismatch")
        result = self.worker.wait_result(self._remaining(deadline), prompt=slot.prompt)
        if result.get("status") == "captcha_required":
            raise BrowserCollectionError("captcha_required")
        if time.monotonic() > deadline:
            raise BrowserCollectionError("reconciliation_timeout")
        if _normalize_session(result.get("session", "")) != _normalize_session(private_session):
            raise BrowserCollectionError("reconciliation_redirect")
        if _normalize_prompt(result.get("user", "")) != _normalize_prompt(slot.prompt):
            raise BrowserCollectionError("reconciliation_mismatch")
        if same_turn and result.get("user_turn_key") != key:
            raise BrowserCollectionError("reconciliation_turn_changed")
        status = result.get("status")
        if status == "streaming":
            raise BrowserCollectionError("reconciliation_streaming")
        if status == "timeout":
            raise BrowserCollectionError("reconciliation_timeout")
        if status == "unconfirmed":
            raise BrowserCollectionError("reconciliation_unconfirmed")
        if status == "probe_failed":
            raise BrowserCollectionError("reconciliation_probe_failed")
        if status == "unmounted":
            raise BrowserCollectionError("reconciliation_unmounted")
        if status != "complete":
            raise BrowserCollectionError("reconciliation_partial")
        answer = (result.get("answer") or "").strip()
        if not answer:
            raise BrowserCollectionError("empty_answer")
        if expected_answer_sha256 is not None and sha256(answer.encode("utf-8")).hexdigest() != expected_answer_sha256:
            raise BrowserCollectionError("reconciliation_answer_mismatch")
        return self._response(private_session, result, deadline)

    @staticmethod
    def _remaining(deadline: float) -> float:
        return max(0.05, deadline - time.monotonic())

    def _require_time(self, deadline: float) -> None:
        if time.monotonic() >= deadline:
            raise BrowserCollectionError("attempt_timeout")

    def _await_prompt(self, prompt: str, deadline: float) -> bool:
        """Wait for the active view to mount its message list and show the frozen question."""
        expected = _normalize_prompt(prompt)
        while time.monotonic() < deadline:
            if self.worker.detect_captcha():
                raise BrowserCollectionError("captcha_required")
            try:
                if _normalize_prompt(self.worker.user_text()) == expected:
                    return True
            except Exception:
                pass
            time.sleep(min(0.3, self._remaining(deadline)))
        return False

    def _confirm_receipt(self, prompt: str, previous: str, deadline: float) -> str:
        """Confirm the current conversation by its live URL and its complete visible question.

        The same monotonic deadline bounds preparation, send, receipt and the answer wait.
        """
        expected = _normalize_prompt(prompt)
        confirmed = None
        last_url = ""
        last_user = ""
        last_trace = 0.0
        while time.monotonic() < deadline:
            if self.worker.detect_captcha():
                raise BrowserCollectionError("captcha_required")
            try:
                last_url = self.worker.current_url()
                current = _normalize_session(last_url)
            except Exception:
                current = ""
            if current and current != previous and CANONICAL_SESSION.fullmatch(current):
                try:
                    last_user = self.worker.user_text()
                    echoed = _normalize_prompt(last_user)
                except Exception:
                    echoed = ""
                if echoed == expected:
                    if confirmed == current:
                        return current
                    confirmed = current
                else:
                    confirmed = None
            else:
                confirmed = None
            now = time.monotonic()
            if now - last_trace >= 10:
                last_trace = now
                self._log_detail({
                    "event": "receipt_trace",
                    "url_kind": "chat" if current else ("root" if last_url.rstrip("/").endswith("/chat") else "other"),
                    "canonical_session": bool(CANONICAL_SESSION.fullmatch(current)),
                    "same_as_previous": current == previous,
                    "user_len": len(last_user),
                    "messages": self.worker.has_messages(),
                })
            time.sleep(min(0.5, self._remaining(deadline)))
        if self.worker.detect_captcha():
            raise BrowserCollectionError("captcha_required")
        self._log_detail({
            "event": "receipt_timeout",
            "previous_kind": "chat" if previous else "root",
            "last_kind": "chat" if _normalize_session(last_url) else (
                "root" if (last_url or "").rstrip("/").endswith("/chat") else "other"),
            "user_len": len(last_user),
            "user_match": _normalize_prompt(last_user) == expected,
            "captcha": self.worker.detect_captcha(),
        })
        # No turn is bound yet, so no screenshot may be written even when capture is enabled.
        raise BrowserCollectionError("submission_unconfirmed")

    def _log_detail(self, detail: dict) -> None:
        """Append a structured, content-free diagnostic line to the private data directory."""
        try:
            self.data_dir.mkdir(parents=True, exist_ok=True)
            with (self.data_dir / "adapter-errors.log").open("a", encoding="utf-8") as stream:
                stream.write(f"{datetime.now(timezone.utc).isoformat()}\t{json.dumps(detail, sort_keys=True)}\n")
        except OSError:
            pass

    def _response(self, session: str, turn: dict, deadline: float) -> BrowserResponse:
        if self.require_identity:
            # Evidence capture and the optional screenshot are only bound to the approved identity.
            self._require_identity()
        answer = turn["answer"].strip()
        response = BrowserResponse("complete", session, answer, (), (), "unknown", "unknown", "unknown",
                                   "inherit", datetime.now(timezone.utc), panel_state="unknown", inline_state="unknown")
        # Leave time to hand the verified answer back to the scheduler.
        reference_deadline = deadline - 0.05
        identity = {"session": session, "prompt": turn.get("user", ""), "answer": answer,
                    "turn_key": turn.get("turn_key"), "deadline": reference_deadline}
        if not identity["turn_key"] or time.monotonic() >= reference_deadline:
            return response
        if self.screenshot:
            try:
                response = replace(response, screenshot=self.worker.screenshot_active_turn(**identity))
            except Exception as error:
                self._log_failure(error)
        try:
            references = self.worker.read_active_references(**identity)
            return _with_references(response, references) if references.get("bound") else response
        except Exception as error:
            self._log_failure(error)
            return response


def _normalize_session(url: str) -> str:
    candidate = (url or "").split("?")[0].split("#")[0].rstrip("/")
    if SESSION_URL.fullmatch(candidate) and not candidate.endswith("/chat"):
        return candidate
    return ""


def _reference_state(check: str, captured: int, reported: int) -> str:
    if check == "not_displayed" and reported == 0:
        return check
    if check == "observed" and 0 < captured == reported:
        return check
    return "unknown"


def _with_references(response: BrowserResponse, references: dict) -> BrowserResponse:
    panel, inline = [], []
    targets = {}
    for item in references["panel"]:
        url, ordinal, title = item["url"], item["ordinal"], item["title"]
        if (type(ordinal) is int and ordinal > 0 and ordinal not in targets
                and isinstance(title, str) and title.strip() and is_public_reference_target(url)):
            panel.append({"ordinal": ordinal, "title": title, "url": url})
            targets[ordinal] = url
    for item in references["inline"]:
        text, start, end = item["text"], item["start"], item["end"]
        if not isinstance(text, str) or not text.strip():
            continue
        if (type(start) is not int or type(end) is not int or not 0 <= start < end <= len(response.answer)
                or response.answer[start:end] != text):
            start = end = None
        url, ordinal = item["url"], item["panel_ordinal"]
        url = url if is_public_reference_target(url) else None
        panel_url = targets.get(ordinal) if type(ordinal) is int else None
        if panel_url is None or (url and urldefrag(url).url != urldefrag(panel_url).url):
            ordinal = None
        inline.append({"text": text, "start": start, "end": end, "url": url, "panel_ordinal": ordinal})
    panel_state = _reference_state(references["panel_state"], len(panel), len(references["panel"]))
    inline_state = _reference_state(references["inline_state"], sum(item["start"] is not None for item in inline),
                                    len(references["inline"]))
    if panel_state == inline_state == "observed":
        aggregate = "panel_and_inline_observed"
    elif panel_state == inline_state == "not_displayed":
        aggregate = "not_displayed"
    elif panel_state == "observed":
        aggregate = "panel_observed"
    elif inline_state == "observed":
        aggregate = "inline_observed"
    else:
        aggregate = "unknown"
    return replace(response, panel=tuple(panel), inline=tuple(inline), citation_state=aggregate,
                   panel_state=panel_state, inline_state=inline_state)


class SkillBrowserSession:
    """Own the worker + adapter lifecycle for one live collection run."""

    def __init__(self, store, profile: SamplingProfile, *, channel: str | None = None,
                 screenshot: bool = False, profile_dir: Path | None = None,
                 account_selector: str | None = None, expected_identity_sha256: str | None = None,
                 require_identity: bool = False) -> None:
        self.worker = None
        self.collector = None
        self.profile = profile
        self.channel = channel
        self.screenshot = screenshot
        self.profile_dir = profile_dir
        self.account_selector = account_selector
        self.expected_identity_sha256 = expected_identity_sha256
        self.require_identity = require_identity
        self._data_dir = skill_data_dir(store)
        self._lock = ProfileLock(profile_dir or self._data_dir)

    async def __aenter__(self) -> DoubaoSkillCollector:
        try:
            await asyncio.to_thread(self._lock.acquire)
        except ProfileLockError as error:
            raise BrowserCollectionError("profile_busy") from error
        self.worker = DoubaoSkillWorker()
        self.collector = DoubaoSkillCollector(
            self.worker, self.profile, data_dir=self._data_dir, channel=self.channel,
            screenshot=self.screenshot, profile_dir=self.profile_dir,
            account_selector=self.account_selector, expected_identity_sha256=self.expected_identity_sha256,
            require_identity=self.require_identity,
        )
        try:
            await self.collector.start()
        except BaseException:
            try:
                await asyncio.to_thread(self.worker.close)
            except BrowserLifecycleError:
                self._lock.quarantine()
                raise
            await asyncio.to_thread(self._lock.release)
            raise
        return self.collector

    async def __aexit__(self, *exc) -> None:
        try:
            await self.collector.close()
        except BrowserLifecycleError:
            # The browser stop is unproven: keep the profile lock and its strong reference so no
            # other session (in this or another process) opens the same profile.
            self._lock.quarantine()
            raise
        await asyncio.to_thread(self._lock.release)
