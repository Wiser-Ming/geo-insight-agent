import threading
import time

import pytest

from geo_insight.collection.skill_worker import BrowserLifecycleError, DoubaoSkillWorker


class FailingBrowser:
    def close(self):
        raise RuntimeError("close exploded")


def test_queued_command_is_cancelled_on_timeout_and_the_worker_is_quarantined():
    worker = DoubaoSkillWorker()
    started = threading.Event()

    def slow():
        started.set()
        time.sleep(0.7)

    thread = threading.Thread(target=lambda: worker.call(slow))
    thread.start()
    assert started.wait(5)
    with pytest.raises(BrowserLifecycleError, match="browser_command_timeout"):
        worker.call(lambda: "late", timeout=0.05)
    assert worker.state == "quarantined"
    with pytest.raises(BrowserLifecycleError, match="browser_worker_unavailable"):
        worker.call(lambda: "never")
    thread.join(5)
    with pytest.raises(BrowserLifecycleError, match="browser_stop_unconfirmed"):
        worker.close()


def test_close_is_idempotent_and_reaps_the_worker_thread():
    worker = DoubaoSkillWorker()
    assert worker.call(lambda: "ok") == "ok"
    thread = worker._thread
    worker.close()
    assert not thread.is_alive() and worker.state == "closed"
    worker.close()
    assert not thread.is_alive()


def test_browser_close_failure_is_reported_and_the_thread_is_reaped():
    worker = DoubaoSkillWorker()
    worker._browser = FailingBrowser()
    with pytest.raises(BrowserLifecycleError, match="browser_close_failed"):
        worker.close()
    assert not worker._thread.is_alive()


def test_send_is_not_started_after_its_deadline():
    from time import monotonic

    class Browser:
        page = None

        def __init__(self):
            self.sent = []

        def send_prepared(self):
            self.sent.append("sent")

        def close(self):
            pass

    worker = DoubaoSkillWorker()
    browser = Browser()
    worker._browser = browser
    with pytest.raises(BrowserLifecycleError, match="attempt_deadline_elapsed"):
        worker.send_once(monotonic() - 1)
    assert browser.sent == []
    worker.close()


def test_vendor_swallowed_close_is_unproven_and_quarantines():
    class SwallowingBrowser:
        def __init__(self):
            from types import SimpleNamespace
            self.page = SimpleNamespace(is_closed=lambda: False)

        def close(self):
            return None

    worker = DoubaoSkillWorker()
    worker._browser = SwallowingBrowser()
    with pytest.raises(BrowserLifecycleError, match="browser_stop_unconfirmed"):
        worker.close()
    assert worker.state == "quarantined"
    assert not worker._thread.is_alive()


def test_wait_timeout_keeps_the_worker_usable():
    import time
    from types import SimpleNamespace

    worker = DoubaoSkillWorker()
    worker._browser = SimpleNamespace(page=None, wait_for_reply_result=lambda timeout, prompt=None: time.sleep(0.3))
    try:
        with pytest.raises(TimeoutError):
            worker.wait_result(0.05, deadline=__import__("time").monotonic() + 0.05)
        assert worker.state == "idle"
    finally:
        worker._browser = None
        worker.close()


def test_page_liveness_dispatches_native_close_without_waiting_for_user_action():
    from types import SimpleNamespace

    class ClosingPage:
        closed = False

        def is_closed(self):
            return self.closed

        def wait_for_timeout(self, _):
            self.closed = True

    worker = DoubaoSkillWorker()
    worker._browser = SimpleNamespace(page=ClosingPage(), close=lambda: None)
    try:
        assert not worker.page_is_open()
    finally:
        worker.close()
