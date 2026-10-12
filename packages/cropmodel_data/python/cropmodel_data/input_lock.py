"""Cross-language advisory locks covering the complete input preparation step."""
import atexit
import os
import sys
from pathlib import Path
import time


def acquire_input_lock(directory, timeout_seconds=86400):
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    handle = open(directory / ".input-preparation.lock", "a+b")
    deadline = time.monotonic() + timeout_seconds
    print(f"[input lock] waiting for {directory}", flush=True, file=sys.stderr)
    while True:
        try:
            handle.seek(0)
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.lockf(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            atexit.register(handle.close)
            print(f"[input lock] acquired {directory}", flush=True, file=sys.stderr)
            return handle
        except OSError:
            if time.monotonic() >= deadline:
                handle.close()
                raise TimeoutError(f"Input preparation lock timed out: {directory}")
            time.sleep(min(1, max(0, deadline - time.monotonic())))


def release_input_lock(handle):
    if handle is None or handle.closed:
        return
    handle.seek(0)
    if os.name == "nt":
        import msvcrt
        msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
    else:
        import fcntl
        fcntl.lockf(handle.fileno(), fcntl.LOCK_UN)
    handle.close()
    atexit.unregister(handle.close)
