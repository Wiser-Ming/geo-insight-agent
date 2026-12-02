from pathlib import Path
import os
import subprocess
import sys
import time

import pytest

from geo_insight.collection.profile_lock import ProfileLock, ProfileLockError


def test_the_same_normalized_profile_cannot_be_opened_twice(tmp_path):
    profile = tmp_path / "browser" / "case" / "consumer-account-abc"
    first = ProfileLock(profile)
    first.acquire()
    try:
        with pytest.raises(ProfileLockError, match="profile_busy"):
            ProfileLock(profile).acquire()
    finally:
        first.release()
    second = ProfileLock(profile).acquire()
    second.release()


def test_another_process_cannot_hold_the_same_profile(tmp_path):
    profile = tmp_path / "browser" / "case" / "consumer-account-xyz"
    ready = tmp_path / "ready"
    script = (
        "import sys, time\n"
        "from pathlib import Path\n"
        "from geo_insight.collection.profile_lock import ProfileLock\n"
        "lock = ProfileLock(Path(sys.argv[1]))\n"
        "lock.acquire()\n"
        "Path(sys.argv[2]).write_text('ready')\n"
        "time.sleep(15)\n"
    )
    root = Path(__file__).resolve().parents[1]
    process = subprocess.Popen(
        [sys.executable, "-B", "-c", script, str(profile), str(ready)],
        cwd=root, env={**os.environ, "PYTHONPATH": str(root / "src")},
        stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
    )
    try:
        deadline = time.monotonic() + 20
        while not ready.exists() and time.monotonic() < deadline and process.poll() is None:
            time.sleep(0.05)
        assert ready.exists(), (process.stderr.read().decode("utf-8", "replace")
                                if process.poll() is not None else "child never acquired the lock")
        with pytest.raises(ProfileLockError, match="profile_busy"):
            ProfileLock(profile).acquire()
    finally:
        process.kill()
        process.wait(timeout=20)
    with ProfileLock(profile):
        pass


def test_quarantined_lock_survives_collection_and_blocks_other_processes(tmp_path):
    import gc

    from geo_insight.collection.profile_lock import release_quarantined

    profile = tmp_path / "browser" / "case" / "consumer-account-quarantine"
    lock = ProfileLock(profile).acquire()
    lock.quarantine()
    del lock
    gc.collect()
    with pytest.raises(ProfileLockError, match="profile_busy"):
        ProfileLock(profile).acquire()

    script = (
        "import sys\n"
        "from pathlib import Path\n"
        "from geo_insight.collection.profile_lock import ProfileLock, ProfileLockError\n"
        "try:\n"
        "    ProfileLock(Path(sys.argv[1])).acquire()\n"
        "except ProfileLockError:\n"
        "    print('busy')\n"
        "else:\n"
        "    print('ok')\n"
    )
    root = Path(__file__).resolve().parents[1]
    result = subprocess.run(
        [sys.executable, "-B", "-c", script, str(profile)], cwd=root,
        env={**os.environ, "PYTHONPATH": str(root / "src")},
        capture_output=True, text=True, timeout=30,
    )
    assert result.stdout.strip() == "busy", result.stderr
    assert release_quarantined(profile) is True
    with ProfileLock(profile):
        pass
