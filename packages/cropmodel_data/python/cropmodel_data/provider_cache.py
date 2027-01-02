"""Converted-input cache identity; raw provider downloads are preserved."""
import glob
import os
import threading
import time
import uuid
from contextlib import contextmanager
from datetime import date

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



class ProviderFileMissing(RuntimeError):
    """The provider answered that it has no such file (HTTP 404 or 410)."""


def checked_today(path):
    """Whether a cached file was downloaded, or compared with the server, today."""
    return date.fromtimestamp(os.path.getmtime(path)) >= date.today()


def download_file(url, dest, valid=None, cached_ok=False, params=None, headers=None,
                  attempts=4, delay_seconds=5, stall_seconds=120, total_seconds=None,
                  sleep=time.sleep):
    """Stream *url* to *dest*; a partial or unreadable file never takes its place.

    ``valid(path)`` checks the finished download before it is published. With
    ``cached_ok`` (*dest* is readable but may be outdated) the transfer is skipped
    when the server's copy has the same size and is not newer. Returns whether a new
    file was published. Raises ``ProviderFileMissing`` when the server has no such
    file, and ``ProviderConnectivityError`` when it stays unreachable or one transfer
    takes longer than ``total_seconds``.
    """
    import requests
    from .provider_retry import ProviderConnectivityError, provider_retry

    name = os.path.basename(dest)
    for old in glob.glob(glob.escape(dest) + ".*.part"):     # left by an interrupted run
        if time.time() - os.path.getmtime(old) > 86400:
            os.unlink(old)

    def operation():
        started = time.monotonic()
        with requests.get(url, params=params, stream=True, timeout=(30, stall_seconds),
                          headers={"Accept-Encoding": "identity", **(headers or {})}) as r:
            if r.status_code in (404, 410):
                raise ProviderFileMissing(f"HTTP {r.status_code}: no such file: {url}")
            if r.status_code in (408, 429) or r.status_code >= 500:
                raise RuntimeError(f"HTTP {r.status_code}: temporarily unavailable: {url}")
            r.raise_for_status()
            if cached_ok and os.path.exists(dest) and _same_as_cached(r.headers, dest):
                os.utime(dest)
                return False
            stage = f"{dest}.{uuid.uuid4().hex}.part"
            try:
                with open(stage, "xb") as fh:
                    for chunk in r.iter_content(chunk_size=1 << 20):
                        fh.write(chunk)
                        if total_seconds and time.monotonic() - started > total_seconds:
                            raise ProviderConnectivityError(
                                f"{name} was not complete after {total_seconds:g} s")
                size = r.headers.get("Content-Length")
                if size is not None and os.path.getsize(stage) != int(size):
                    raise RuntimeError(f"temporarily unavailable: {name} arrived incomplete")
                if valid is not None and not valid(stage):
                    raise RuntimeError(f"temporarily unavailable: {name} arrived unreadable")
                os.replace(stage, dest)
            finally:
                if os.path.exists(stage):
                    os.unlink(stage)
            return True

    return provider_retry(operation, attempts=attempts, delay_seconds=delay_seconds, sleep=sleep)


def period_file(urls, dest, last_day, start, end, **download):
    """Path of a provider file for the days *start* to *end*, fetched when needed.

    ``last_day(path)`` gives a file's newest day, or None when it cannot be read. A
    cached file that ends before *end* is compared with the server once a day. Returns
    None when the provider has not published the period yet; an outage always raises, so
    a caller never mistakes it for missing data.
    """
    from .weather_gridded_common import LATENCY_WINDOW_DAYS
    today = date.today()
    cached = last_day(dest) if os.path.exists(dest) else None
    if cached is not None and (cached >= end or checked_today(dest)):
        return dest
    missing = failure = None
    for url in urls:
        try:
            download_file(url, dest, valid=lambda path: last_day(path) is not None,
                          cached_ok=cached is not None, **download)
            return dest
        except ProviderFileMissing as exc:
            missing = exc
        except Exception as exc:  # noqa: BLE001
            failure = exc
    if cached is not None and (today - cached).days <= LATENCY_WINDOW_DAYS:
        print(f"  {os.path.basename(dest)} could not be refreshed ({failure or missing}); "
              f"using the cached copy, which ends on {cached}.")
        return dest
    if failure is not None:
        raise failure
    # Providers publish by month, so the first month decides whether a file is due.
    if (today - start).days <= 31 + LATENCY_WINDOW_DAYS:
        return None
    raise missing


def refreshed_file(url, dest, valid, **download):
    """Path of a station list or index, compared with the server at most once a day.

    The cached copy stays in use when the server cannot be reached.
    """
    cached = os.path.exists(dest) and valid(dest)
    if cached and checked_today(dest):
        return dest
    try:
        download_file(url, dest, valid=valid, cached_ok=cached, **download)
    except Exception as exc:  # noqa: BLE001
        if not cached:
            raise
        print(f"  {os.path.basename(dest)} could not be refreshed ({exc}); using the cached copy.")
    return dest


def _same_as_cached(headers, dest):
    from email.utils import parsedate_to_datetime
    size, modified = headers.get("Content-Length"), headers.get("Last-Modified")
    if size is None or int(size) != os.path.getsize(dest):
        return False
    return modified is None or parsedate_to_datetime(modified).timestamp() <= os.path.getmtime(dest)


CONVERSION_SCHEMA = "weather-soil-20261008-v1"

def prepare_provider_output(output_dir, provider):
    """Prepare the directory without provenance gates; providers validate files.

    Existing conversion markers are ignored and preserved. No marker is written.
    """
    os.makedirs(output_dir, exist_ok=True)
