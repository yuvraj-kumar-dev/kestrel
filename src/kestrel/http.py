"""HTTP with retries, backoff and a per-host concurrency limit.

Retries 429, 5xx, timeouts and connection errors (3 attempts by default), with exponential
backoff plus jitter, honoring Retry-After (seconds or HTTP date, capped). Other 4xx are final.
"""

from __future__ import annotations

import random
import threading
import time
from email.utils import parsedate_to_datetime
from urllib.parse import urlsplit

import httpx

USER_AGENT = "kestrel/0.1 (personal job search tool)"
RETRY_STATUS = {429, 500, 502, 503, 504}
# Hosts that rate-limit parallel requests hard (Workable answers 429 at 4 in flight).
HOST_LIMITS = {"apply.workable.com": 1}


def _retry_after(resp: httpx.Response, cap: float) -> float | None:
    value = resp.headers.get("Retry-After")
    if not value:
        return None
    try:
        return min(float(value), cap)
    except ValueError:
        try:
            delay = parsedate_to_datetime(value).timestamp() - time.time()
            return min(max(delay, 0), cap)
        except (TypeError, ValueError):
            return None


class RetryingClient:
    def __init__(self, client: httpx.Client | None = None, attempts: int = 3, base_delay: float = 1.0,
                 max_delay: float = 30.0, per_host: int = 4, sleep=time.sleep):
        self.client = client or httpx.Client(timeout=30, follow_redirects=True)
        self._own = client is None
        self.attempts, self.base_delay, self.max_delay = attempts, base_delay, max_delay
        self.sleep = sleep
        self.per_host = per_host
        self._locks: dict[str, threading.Semaphore] = {}
        self._locks_guard = threading.Lock()

    def _host_lock(self, url: str) -> threading.Semaphore:
        host = urlsplit(url).hostname or ""
        with self._locks_guard:
            if host not in self._locks:
                self._locks[host] = threading.Semaphore(min(self.per_host, HOST_LIMITS.get(host, self.per_host)))
            return self._locks[host]

    def _backoff(self, attempt: int) -> float:
        return min(self.base_delay * 2 ** attempt, self.max_delay) * random.uniform(0.75, 1.25)

    def get(self, url: str, headers: dict | None = None) -> httpx.Response:
        headers = {"User-Agent": USER_AGENT, **(headers or {})}
        for attempt in range(self.attempts):
            last = attempt == self.attempts - 1
            try:
                with self._host_lock(url):
                    resp = self.client.get(url, headers=headers)
            except (httpx.TimeoutException, httpx.TransportError):
                if last:
                    raise
                self.sleep(self._backoff(attempt))
                continue
            if resp.status_code not in RETRY_STATUS or last:
                return resp
            self.sleep(_retry_after(resp, self.max_delay) or self._backoff(attempt))
        raise AssertionError("unreachable")

    def close(self):
        if self._own:
            self.client.close()
