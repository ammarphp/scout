"""Advisory cross-job lock so launchd jobs never overlap on the same DB."""
import contextlib
import fcntl
import os
import time
from pathlib import Path

LOCK_PATH = Path("~/.scout/scout.lock").expanduser()


@contextlib.contextmanager
def hold(job: str, wait: float = 0.0):
    """Yield True if the lock was acquired, False otherwise.

    wait: seconds to keep retrying before giving up.
    """
    LOCK_PATH.parent.mkdir(parents=True, exist_ok=True)
    fh = open(LOCK_PATH, "a+")
    deadline = time.monotonic() + wait
    acquired = False
    while True:
        try:
            fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
            acquired = True
            break
        except OSError:
            if time.monotonic() >= deadline:
                break
            time.sleep(0.5)
    try:
        if acquired:
            fh.seek(0)
            fh.truncate()
            fh.write(f"{job} pid={os.getpid()}\n")
            fh.flush()
        yield acquired
    finally:
        if acquired:
            fcntl.flock(fh, fcntl.LOCK_UN)
        fh.close()


def holder() -> str:
    try:
        return LOCK_PATH.read_text().strip()
    except OSError:
        return ""
