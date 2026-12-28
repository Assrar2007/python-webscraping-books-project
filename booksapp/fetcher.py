"""HTTP layer: one pooled session, polite rate limiting, bounded retries.

Deliberately conservative — the source is a public scraping sandbox, but the
same rules apply: identify ourselves, keep a floor between requests, honour
timeouts, retry only transient failures, and never attempt to work around a
block (403/404 are returned to the caller as failures, not retried).
"""

from __future__ import annotations

import threading
import time

import requests

from .config import FetchConfig, fetch_config

#: Status codes worth retrying. 429/5xx are transient; 4xx otherwise is not.
RETRY_STATUS = frozenset({429, 500, 502, 503, 504})


class FetchError(Exception):
    """A page could not be retrieved after the configured retries."""


class Fetcher:
    """Thread-safe, rate-limited HTML fetcher."""

    def __init__(self, config: FetchConfig | None = None, session: requests.Session | None = None):
        self.config = config or fetch_config()
        self.session = session or requests.Session()
        self.session.headers.update(
            {
                "User-Agent": self.config.user_agent,
                "Accept": "text/html,application/xhtml+xml",
                "Accept-Encoding": "gzip, deflate",
            }
        )
        self._lock = threading.Lock()
        self._next_allowed = 0.0
        self.requests_made = 0

    def _wait_turn(self) -> None:
        with self._lock:
            now = time.monotonic()
            if now < self._next_allowed:
                time.sleep(self._next_allowed - now)
            self._next_allowed = max(now, self._next_allowed) + self.config.min_interval

    def get_html(self, url: str) -> str:
        """Fetch ``url`` and return decoded HTML, retrying transient failures.

        The source serves UTF-8 but omits the charset from its Content-Type
        header, so ``requests`` would otherwise decode as latin-1 and produce
        ``Â£`` mojibake. We pin the encoding from the document itself.
        """
        last_error: Exception | None = None
        for attempt in range(self.config.max_retries + 1):
            if attempt:
                time.sleep(self.config.backoff_factor * (2 ** (attempt - 1)))
            self._wait_turn()
            try:
                self.requests_made += 1
                response = self.session.get(url, timeout=self.config.timeout)
            except requests.RequestException as exc:
                last_error = exc
                continue

            if response.status_code in RETRY_STATUS:
                last_error = FetchError(f"HTTP {response.status_code} for {url}")
                continue
            if response.status_code >= 400:
                raise FetchError(f"HTTP {response.status_code} for {url}")

            if not response.encoding or response.encoding.lower() == "iso-8859-1":
                response.encoding = response.apparent_encoding or "utf-8"
            return response.text

        raise FetchError(
            f"Gave up on {url} after {self.config.max_retries + 1} attempts: {last_error}"
        )

    def close(self) -> None:
        self.session.close()

    def __enter__(self) -> Fetcher:
        return self

    def __exit__(self, *exc_info) -> None:
        self.close()
