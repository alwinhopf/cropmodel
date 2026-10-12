"""Converted-input cache identity; raw provider downloads are preserved."""
import json
import os
import tempfile
import threading
import time
from contextlib import contextmanager

_CACHE_THREAD_LOCKS = {}
_CACHE_THREAD_GUARD = threading.Lock()


@contextmanager
def cache_file_lock(path, max_wait_sec=240):
    """Kernel byte-range lock compatible with native R filelock, crash-safe."""
    with _CACHE_THREAD_GUARD:
        local = _CACHE_THREAD_LOCKS.setdefault(os.path.abspath(path), threading.Lock())
    start = time.monotonic()
    if not local.acquire(timeout=max_wait_sec):
        raise TimeoutError("Provider cache lock timed out")
    stream = None
    try:
        stream = open(path, "a+b")
        while True:
            try:
                if os.name == "nt":
                    import msvcrt
                    stream.seek(0); msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl
                    fcntl.lockf(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError:
                if time.monotonic() - start >= max_wait_sec:
                    raise TimeoutError("Provider cache lock timed out")
                time.sleep(.1)
        yield
    finally:
        if stream is not None: stream.close()
        local.release()

CONVERSION_SCHEMA = "weather-soil-20261008-v1"

def prepare_provider_output(output_dir, provider):
    """Prepare the directory without provenance gates; providers validate files.

    Existing conversion markers are ignored and preserved. No marker is written.
    """
    os.makedirs(output_dir, exist_ok=True)
