"""Cross-process exclusivity for one dedicated browser profile.

The lock is a byte-range lock on a sibling ``.lock`` file so the profile directory itself stays
untouched.  A second process (or a second session in this process) that cannot take the lock must
treat the profile as busy instead of opening a conflicting browser.
"""

from contextlib import AbstractContextManager
import os
from pathlib import Path
import threading

try:  # Windows
    import msvcrt
except ImportError:  # pragma: no cover - exercised on POSIX
    msvcrt = None

try:  # POSIX
    import fcntl
except ImportError:  # pragma: no cover - exercised on Windows
    fcntl = None


class ProfileLockError(RuntimeError):
    """The same normalized browser profile is already owned by another live session."""


_HELD: set[str] = set()
_QUARANTINED: dict[str, "ProfileLock"] = {}
_HELD_GUARD = threading.Lock()


def profile_lock_path(directory: Path) -> Path:
    directory = directory.resolve()
    return directory.parent / (directory.name + ".lock")


def release_quarantined(directory: Path) -> bool:
    """Explicitly clear a quarantined profile after its browser stop was confirmed."""
    key = str(profile_lock_path(directory)).casefold()
    with _HELD_GUARD:
        lock = _QUARANTINED.pop(key, None)
    if lock is None:
        return False
    lock.release()
    return True


class ProfileLock(AbstractContextManager):
    def __init__(self, directory: Path) -> None:
        self.path = profile_lock_path(directory)
        self._handle = None
        self._key = str(self.path).casefold()

    def acquire(self) -> "ProfileLock":
        with _HELD_GUARD:
            if self._key in _HELD:
                raise ProfileLockError("profile_busy")
            _HELD.add(self._key)
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            handle = self.path.open("a+b")
        except OSError:
            self._drop()
            raise ProfileLockError("profile_busy") from None
        try:
            if self.path.stat().st_size == 0:
                handle.write(b"\0")
                handle.flush()
            _lock(handle)
        except OSError:
            handle.close()
            self._drop()
            raise ProfileLockError("profile_busy") from None
        self._handle = handle
        return self

    def quarantine(self) -> None:
        """Keep the OS lock and a process-lifetime strong reference after an unproven stop."""
        with _HELD_GUARD:
            _QUARANTINED[self._key] = self

    def release(self) -> None:
        if self._handle is not None:
            try:
                _unlock(self._handle)
            finally:
                self._handle.close()
                self._handle = None
        with _HELD_GUARD:
            _QUARANTINED.pop(self._key, None)
        self._drop()

    def _drop(self) -> None:
        with _HELD_GUARD:
            _HELD.discard(self._key)

    def __enter__(self) -> "ProfileLock":
        return self.acquire()

    def __exit__(self, *exc) -> None:
        self.release()


def _lock(handle) -> None:
    os.fsync(handle.fileno())
    if msvcrt is not None:
        handle.seek(0)
        msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
    elif fcntl is not None:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    else:  # pragma: no cover - no supported platform
        raise OSError("No supported file locking primitive")


def _unlock(handle) -> None:
    if msvcrt is not None:
        handle.seek(0)
        msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
    elif fcntl is not None:
        fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
