"""A small resilient HTTP client shared by adapters that fetch pages directly.

The two default live adapters (Metron, Marvel) go through their own vetted
wrapper libraries, which manage HTTP themselves. This client exists for the
fixture adapter's optional URL mode and for any future HTML/structured-page
adapter, so those all inherit consistent timeouts, retries, a descriptive user
agent, and a polite minimum interval between requests.
"""

from __future__ import annotations

import threading
import time

import httpx
from tenacity import (
    retry,
    retry_if_exception_type,
    stop_after_attempt,
    wait_exponential,
)

from .config import Settings
from .logging_config import get_logger

log = get_logger("comic_tracker.http")

_RETRYABLE = (httpx.TimeoutException, httpx.TransportError, httpx.HTTPStatusError)


class PoliteClient:
    """Thin wrapper over httpx.Client enforcing a minimum request interval."""

    def __init__(self, settings: Settings):
        self._settings = settings
        self._lock = threading.Lock()
        self._last_request = 0.0
        self._client = httpx.Client(
            timeout=settings.http_timeout_seconds,
            headers={"User-Agent": settings.http_user_agent},
            follow_redirects=True,
        )

    def _throttle(self) -> None:
        with self._lock:
            elapsed = time.monotonic() - self._last_request
            wait = self._settings.request_min_interval_seconds - elapsed
            if wait > 0:
                time.sleep(wait)
            self._last_request = time.monotonic()

    def get(self, url: str, **kwargs) -> httpx.Response:
        settings = self._settings

        @retry(
            reraise=True,
            stop=stop_after_attempt(settings.http_max_retries),
            wait=wait_exponential(multiplier=1, min=1, max=30),
            retry=retry_if_exception_type(_RETRYABLE),
        )
        def _do() -> httpx.Response:
            self._throttle()
            log.debug("http_get", extra={"url": url})
            resp = self._client.get(url, **kwargs)
            resp.raise_for_status()
            return resp

        return _do()

    def close(self) -> None:
        self._client.close()

    def __enter__(self) -> "PoliteClient":
        return self

    def __exit__(self, *exc) -> None:
        self.close()
