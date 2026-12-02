"""Thread-affine wrapper around the vendored doubao-playwright-skill browser.

The vendored module uses Playwright's synchronous API.  Its ``DoubaoBrowser``
instance must only ever be touched from the thread that created it, so a single
dedicated worker thread owns the instance and every call is marshalled there.

Every call shares one bounded deadline.  A command that times out before it
starts is cancelled from the queue; a command that was already running leaves
the browser in an unknown state, so the worker is quarantined and refuses new
commands instead of pretending the profile is free.
"""

from concurrent.futures import Future, TimeoutError as FutureTimeout
import importlib.util
import queue
import threading
from pathlib import Path
from time import monotonic

from playwright.sync_api import Error as PlaywrightError


class BrowserLifecycleError(RuntimeError):
    """The browser session could not be proven started, stopped or still usable."""


def vendor_directory() -> Path:
    """Locate the vendored sources both in a source checkout and in an installed wheel."""
    packaged = Path(__file__).resolve().parent.parent / "vendor" / "doubao-playwright-skill"
    if packaged.is_dir():
        return packaged
    checkout = Path(__file__).resolve().parents[3] / "third_party" / "doubao-playwright-skill"
    if checkout.is_dir():
        return checkout
    raise LookupError("The vendored doubao-playwright-skill sources are missing")


def load_skill_core():
    """Load the vendored core by path without polluting ``sys.path``."""
    path = vendor_directory() / "doubao_core.py"
    spec = importlib.util.spec_from_file_location("geo_vendor_doubao_core", path)
    if spec is None or spec.loader is None:
        raise LookupError("Cannot load the vendored doubao core")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def visible_identity_text(page, selector: str) -> str:
    """Return exactly one visible match's text; hidden, duplicated or missing matches yield empty."""
    nodes = page.locator(selector)
    visible = []
    for index in range(nodes.count()):
        node = nodes.nth(index)
        try:
            if node.is_visible():
                visible.append((node.inner_text() or "").strip())
        except Exception:
            continue
    return visible[0] if len(visible) == 1 else ""


def _proven_stopped(browser) -> bool:
    """A stop is only proven when the owned page is observably closed."""
    page = getattr(browser, "page", None)
    if page is None:
        return True
    try:
        return bool(page.is_closed())
    except Exception:
        return True


class DoubaoSkillWorker:
    """Own one vendored DoubaoBrowser inside a single dedicated thread."""

    def __init__(self) -> None:
        self._queue: queue.Queue = queue.Queue()
        self._browser = None
        self._lock = threading.Lock()
        self._state = "idle"
        self._thread = threading.Thread(target=self._loop, name="doubao-skill-browser", daemon=True)
        self._thread.start()

    @property
    def state(self) -> str:
        return self._state

    def _loop(self) -> None:
        while True:
            item = self._queue.get()
            if item is None:
                return
            function, future = item
            if not future.set_running_or_notify_cancel():
                continue
            try:
                future.set_result(function())
            except BaseException as error:  # propagate to the waiting caller
                future.set_exception(error)

    def _submit(self, function) -> Future:
        future: Future = Future()
        self._queue.put((function, future))
        return future

    def _quarantine(self) -> None:
        with self._lock:
            self._state = "quarantined"
        while True:
            try:
                item = self._queue.get_nowait()
            except queue.Empty:
                return
            if item is not None:
                item[1].cancel()

    def call(self, function, timeout: float | None = None, *, quarantine_on_timeout: bool = True):
        with self._lock:
            if self._state in {"closing", "closed", "quarantined"}:
                raise BrowserLifecycleError("browser_worker_unavailable")
        future = self._submit(function)
        try:
            return future.result(timeout=timeout)
        except FutureTimeout:
            future.cancel()
            if not quarantine_on_timeout:
                raise TimeoutError("browser_command_timeout") from None
            self._quarantine()
            raise BrowserLifecycleError("browser_command_timeout") from None

    def launch(self, *, data_dir: Path, channel: str | None = None, headless: bool = False,
               profile_dir: Path | None = None) -> bool:
        module = load_skill_core()

        def start() -> bool:
            self._browser = module.DoubaoBrowser(headless=headless, data_dir=str(data_dir), channel=channel,
                                                 profile_dir=str(profile_dir) if profile_dir else None)
            self._browser.launch()
            return True

        return self.call(start, timeout=120)

    @property
    def browser(self):
        if self._browser is None:
            raise RuntimeError("The vendored browser has not been launched")
        return self._browser

    def is_logged_in(self) -> bool:
        return self.call(lambda: self.browser.is_logged_in())

    def detect_captcha(self) -> bool:
        return self.call(lambda: self.browser.detect_captcha())

    def focus_page(self) -> None:
        def focus():
            page = self.browser.page
            try:
                session = page.context.new_cdp_session(page)
                try:
                    window = session.send("Browser.getWindowForTarget")
                    if window["bounds"].get("windowState") == "minimized":
                        session.send("Browser.setWindowBounds",
                                     {"windowId": window["windowId"], "bounds": {"windowState": "normal"}})
                finally:
                    session.detach()
            except PlaywrightError:
                pass  # Activating the tab remains useful if native window bounds are unavailable.
            page.bring_to_front()

        self.call(focus, timeout=5, quarantine_on_timeout=False)

    def page_is_open(self) -> bool:
        def check():
            page = self.browser.page
            if page is None or page.is_closed():
                return False
            try:
                # A protocol round trip lets sync Playwright dispatch a native close event.
                page.wait_for_timeout(0)
            except PlaywrightError:
                return False
            return not page.is_closed()

        return self.call(check, timeout=3, quarantine_on_timeout=False)

    def current_url(self) -> str:
        return self.call(lambda: self.browser.get_current_url())

    def new_conversation(self) -> bool:
        return self.call(lambda: self.browser.create_new_conversation())

    def assistant_text(self) -> str:
        return self.call(lambda: self.browser.read_current_conversation())

    def prepare(self, prompt: str) -> bool:
        """Prepare the editor only; no send action may happen inside this call."""
        return self.call(lambda: self.browser.prepare_message(prompt))

    def settle(self, seconds: float) -> None:
        """Let the view finish a transition before preparing; never sends."""
        self.call(lambda: self.browser.page.wait_for_timeout(int(seconds * 1000)))

    def send_once(self, deadline: float | None = None) -> str:
        """Perform exactly one send action at the actual deadline boundary."""

        def send() -> str:
            if deadline is not None and monotonic() >= deadline:
                raise BrowserLifecycleError("attempt_deadline_elapsed")
            return self.browser.send_prepared()

        timeout = max(0.05, deadline - monotonic()) if deadline is not None else None
        return self.call(send, timeout=timeout)

    def has_messages(self) -> bool:
        return self.call(lambda: self.browser.has_messages())

    def user_text(self) -> str:
        return self.call(lambda: self.browser.current_user_text())

    def user_turn_key(self) -> str:
        return self.call(lambda: (self.browser.read_active_turn() or {}).get("user_turn_key", ""))

    def send(self, prompt: str) -> None:
        """Compatibility helper; performs preparation and one send."""
        self.call(lambda: self.browser.send_message(prompt))

    def wait_result(self, timeout: float, prompt: str | None = None, deadline: float | None = None) -> dict:
        limit = max(0.05, (deadline if deadline is not None else monotonic() + timeout) - monotonic())
        return self.call(lambda: self.browser.wait_for_reply_result(timeout=timeout, prompt=prompt),
                         timeout=limit, quarantine_on_timeout=False)

    def read_active_references(self, *, session, prompt, answer, turn_key, deadline) -> dict:
        return self.call(
            lambda: self.browser.read_active_references(
                session=session, prompt=prompt, answer=answer, turn_key=turn_key, deadline=deadline,
            ),
            timeout=max(0, deadline - monotonic()),
        )

    def screenshot_active_turn(self, *, session, prompt, answer, turn_key, deadline) -> bytes | None:
        def owns(turn):
            visible = turn.get("session", "").split("?", 1)[0].split("#", 1)[0].rstrip("/")
            return (visible == session.rstrip("/") and turn.get("turn_key") == turn_key
                    and turn.get("user", "").strip() == prompt.strip() and turn.get("answer", "").strip() == answer)

        def capture():
            if monotonic() >= deadline or not owns(self.browser.read_active_turn() or {}):
                return None
            remaining = deadline - monotonic()
            if remaining <= 0:
                return None
            image = self.browser.page.screenshot(timeout=max(1, int(remaining * 1000)))
            return image if owns(self.browser.read_active_turn() or {}) else None

        return self.call(capture, timeout=max(0, deadline - monotonic()))

    def evaluate(self, script: str):
        return self.call(lambda: self.browser.page.evaluate(script))

    def page_content(self) -> str:
        return self.call(lambda: self.browser.page.content())

    def visible_text(self, selector: str) -> str:
        """Return the text of exactly one visible match; hidden or ambiguous matches are empty."""

        def read() -> str:
            return visible_identity_text(self.browser.page, selector)

        return self.call(read)

    def goto(self, url: str) -> None:
        self.call(lambda: self.browser.page.goto(url, wait_until="domcontentloaded", timeout=45000))

    def screenshot(self) -> bytes:
        return self.call(lambda: self.browser.page.screenshot())

    def close(self, timeout: float = 30) -> None:
        """Stop the browser and its thread; never report success it could not prove."""
        with self._lock:
            if self._state == "closed":
                return
            if self._state == "quarantined":
                self._queue.put(None)
                self._thread.join(timeout=10)
                raise BrowserLifecycleError("browser_stop_unconfirmed")
            self._state = "closing"
        close_error = None
        stop_unproven = False
        if self._browser is not None:

            def shutdown() -> bool:
                browser = self.browser
                browser.close()
                return _proven_stopped(browser)

            future = self._submit(shutdown)
            try:
                stop_unproven = not future.result(timeout=timeout)
            except FutureTimeout:
                future.cancel()
                self._quarantine()
                self._queue.put(None)
                self._thread.join(timeout=10)
                raise BrowserLifecycleError("browser_stop_unconfirmed") from None
            except BaseException as error:  # the close call itself failed
                close_error = error
            finally:
                if self._state != "quarantined":
                    self._browser = None
        if stop_unproven:
            self._quarantine()
            self._queue.put(None)
            self._thread.join(timeout=10)
            raise BrowserLifecycleError("browser_stop_unconfirmed")
        self._queue.put(None)
        self._thread.join(timeout=10)
        if self._thread.is_alive():
            self._quarantine()
            raise BrowserLifecycleError("browser_stop_unconfirmed")
        with self._lock:
            self._state = "closed"
        if close_error is not None:
            raise BrowserLifecycleError("browser_close_failed") from close_error
