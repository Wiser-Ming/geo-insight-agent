import asyncio
from threading import Lock

from geo_insight.collection.doubao_page import BrowserCollectionError


class CaptchaHandoff:
    """Transfer the user's confirmation to the running browser loop."""

    def __init__(self) -> None:
        self._lock = Lock()
        self._state: str | None = None
        self._focus_requested = False

    @property
    def state(self) -> str | None:
        with self._lock:
            return self._state

    def confirm(self) -> bool:
        with self._lock:
            if self._state not in {"awaiting_input", "captcha_required", "login_required", "account_unverified", "unexpected_page"}:
                return False
            self._state = "checking"
            return True

    def request_focus(self) -> bool:
        with self._lock:
            if self._state is None or self._state == "checking":
                return False
            self._focus_requested = True
            return True

    def _take_focus_request(self) -> bool:
        with self._lock:
            requested = self._focus_requested
            self._focus_requested = False
            return requested

    def _set_state(self, state: str | None) -> None:
        with self._lock:
            self._state = state

    async def wait(self, focus, check, should_wait, *, is_open=None, interval: float = 0.4) -> bool:
        if not should_wait():
            return False
        with self._lock:
            self._state = "awaiting_input"
            self._focus_requested = True
        try:
            while should_wait():
                if is_open and not await is_open():
                    return False
                if self._take_focus_request():
                    try:
                        await focus()
                    except (BrowserCollectionError, TimeoutError):
                        pass  # The user can still switch from the taskbar.
                if self.state == "checking":
                    try:
                        await check()
                    except BrowserCollectionError as error:
                        if str(error) not in {"captcha_required", "login_required", "account_unverified", "unexpected_page"}:
                            return False
                        self._set_state(str(error))
                    else:
                        return should_wait()
                await asyncio.sleep(interval)
            return False
        finally:
            with self._lock:
                self._state = None
                self._focus_requested = False
