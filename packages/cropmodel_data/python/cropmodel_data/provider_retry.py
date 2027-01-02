"""Bounded network backoff and bounded submission for large provider queues."""
import re
import threading
import time
import math
from collections import OrderedDict
from concurrent.futures import Future, ThreadPoolExecutor, wait, FIRST_COMPLETED

class ProviderConnectivityError(RuntimeError):
    """Stop a provider stream without classifying points as no coverage."""

def provider_transient(error):
    # An HTTP status decides where there is one: the digits of a URL would mislead.
    status = getattr(getattr(error, "response", None), "status_code", None)
    if isinstance(status, int):
        return status in (408, 429, 502, 503, 504)
    if re.search(r"certificate|peer verification|unknown ca", str(error), re.I):
        return False
    return bool(re.search(r"resolve host|resolv.*host|name resolution|nodename nor servname|connection|connect to|ssl connect error|ssl handshake|tls handshake|unexpected eof|timed? ?out|timeout|429|50[234]|temporarily unavailable", str(error), re.I))

def provider_retry(operation, attempts=5, delay_seconds=5, sleep=time.sleep,
                   max_delay_seconds=60):
    if (not isinstance(attempts, int) or isinstance(attempts, bool) or attempts < 1
            or not math.isfinite(delay_seconds) or delay_seconds < 0
            or not math.isfinite(max_delay_seconds) or max_delay_seconds < 0):
        raise ValueError("Retry attempts must be a positive integer and delays finite and nonnegative")
    for attempt in range(attempts):
        try:
            return operation()
        except Exception as exc:
            if not provider_transient(exc):
                raise
            if attempt + 1 == attempts:
                raise ProviderConnectivityError(f"Provider connectivity unavailable after bounded retries: {exc}") from exc
            delay = min(delay_seconds * 2**attempt, max_delay_seconds)
            print(f"Provider connection failed; retry {attempt + 2}/{attempts} in {delay} seconds")
            sleep(delay)

def shared_fetch(fetch, key, keep=32):
    """Wrap *fetch* so that calls with the same ``key(*args)`` share one download.

    Concurrent calls wait for the first one. The *keep* newest results stay in memory;
    a failure is not kept.
    """
    results, guard = OrderedDict(), threading.Lock()

    def shared(*args):
        name = key(*args)
        with guard:
            future = results.get(name)
            first = future is None
            if first:
                future = results[name] = Future()
                if len(results) > keep:
                    results.popitem(last=False)
        if first:
            try:
                future.set_result(fetch(*args))
            except BaseException as exc:
                with guard:
                    results.pop(name, None)
                future.set_exception(exc)
        return future.result().copy()

    return shared

def bounded_map(function, jobs, workers):
    """Submit only one job per worker ahead; cancel pending jobs on failure."""
    jobs = iter(jobs)
    if workers == 1:
        for job in jobs:
            yield function(job)
        return
    with ThreadPoolExecutor(max_workers=workers) as pool:
        pending = set()
        try:
            for _ in range(workers):
                job = next(jobs, None)
                if job is not None:
                    pending.add(pool.submit(function, job))
            while pending:
                done, pending = wait(pending, return_when=FIRST_COMPLETED)
                for future in done:
                    yield future.result()
                    job = next(jobs, None)
                    if job is not None:
                        pending.add(pool.submit(function, job))
        finally:
            for future in pending:
                future.cancel()
