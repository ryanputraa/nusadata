"""A polite HTTP client: robots.txt, per-host pacing, retries and conditional GETs."""

from __future__ import annotations

import email.utils
import json
import logging
import random
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC
from typing import Any, Protocol
from urllib.parse import urlsplit

import httpx

from . import __version__
from .ratelimit import HostRateLimiter
from .robots import RobotsPolicy

log = logging.getLogger(__name__)

DEFAULT_USER_AGENT = (
    f"nusadata/{__version__} (+https://github.com/ryanputraa/nusadata; polite open-data collector)"
)
RETRY_STATUSES = {408, 429, 500, 502, 503, 504}
#: How much of an error response body is kept on FetchError (APIs put messages there).
ERROR_BODY_LIMIT = 2000


class DisallowedByRobots(RuntimeError):
    """Raised when robots.txt forbids fetching a URL."""


class FetchError(RuntimeError):
    """Raised when a request fails for good: after retries, or with a non-retryable status."""

    def __init__(
        self,
        url: str,
        status: int | None,
        message: str,
        body: str = "",
        retry_after: float | None = None,
    ) -> None:
        super().__init__(f"{message} ({url}, status={status})")
        self.url = url
        self.status = status
        self.reason = message
        self.body = body
        self.retry_after = retry_after


class ValidatorCache(Protocol):
    """Stores ETag / Last-Modified so unchanged resources are not downloaded twice."""

    def get_validators(self, url: str) -> tuple[str | None, str | None]: ...

    def set_validators(self, url: str, etag: str | None, last_modified: str | None) -> None: ...


@dataclass
class Response:
    url: str
    status: int
    text: str
    not_modified: bool = False

    def json(self) -> Any:
        try:
            return json.loads(self.text)
        except ValueError as exc:
            snippet = " ".join(self.text[:80].split())
            raise FetchError(
                self.url, self.status, f"response is not valid JSON (starts with {snippet!r})"
            ) from exc


class HttpClient(Protocol):
    """What a source needs from a client. :class:`PoliteClient` is the implementation."""

    def get(
        self, url: str, params: Mapping[str, Any] | None = None, conditional: bool = True
    ) -> Response: ...


def _retry_after_seconds(value: str | None) -> float | None:
    """Seconds to wait from a ``Retry-After`` header (delta-seconds or an HTTP date)."""
    if not value or not value.strip():
        return None
    value = value.strip()
    if value.isdigit():
        return float(value)
    try:
        parsed = email.utils.parsedate_to_datetime(value)
    except (TypeError, ValueError, IndexError):
        return None
    if parsed.tzinfo is None:  # "-0000" means UTC with no zone information
        parsed = parsed.replace(tzinfo=UTC)
    return max(0.0, parsed.timestamp() - time.time())


class PoliteClient:
    """Wraps ``httpx.Client`` with the manners a public-data crawler should have.

    * identifies itself with a descriptive User-Agent;
    * reads robots.txt once per host, obeys it and its ``Crawl-delay``;
    * keeps a minimum interval between requests to the same host;
    * retries timeouts, 408, 429 and 5xx with capped, jittered exponential backoff;
    * honours ``Retry-After``: waits when it is short, and when it is longer than
      ``max_retry_after`` gives up and leaves the host alone until that time;
    * sends ``If-None-Match`` / ``If-Modified-Since`` when a validator cache is set.
    """

    def __init__(
        self,
        user_agent: str = DEFAULT_USER_AGENT,
        rate_limiter: HostRateLimiter | None = None,
        validator_cache: ValidatorCache | None = None,
        max_retries: int = 4,
        backoff_base: float = 1.5,
        max_backoff: float = 60.0,
        jitter: float = 0.1,
        max_retry_after: float = 120.0,
        timeout: float = 30.0,
        respect_robots: bool = True,
        transport: httpx.BaseTransport | None = None,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.user_agent = user_agent
        self.rate_limiter = rate_limiter or HostRateLimiter()
        self.validator_cache = validator_cache
        self.max_retries = max_retries
        self.backoff_base = backoff_base
        self.max_backoff = max_backoff
        self.jitter = jitter
        self.max_retry_after = max_retry_after
        self.respect_robots = respect_robots
        self._sleep = sleep
        self._clock = clock
        self._not_before: dict[str, float] = {}
        self._client = httpx.Client(
            headers={"User-Agent": user_agent, "Accept-Encoding": "gzip, deflate"},
            timeout=timeout,
            follow_redirects=True,
            transport=transport,
        )
        self.robots = RobotsPolicy(user_agent, self._fetch_robots, clock=clock)
        self.stats = {"requests": 0, "not_modified": 0, "retries": 0}

    def _fetch_robots(self, robots_url: str) -> tuple[int, str]:
        self.rate_limiter.wait(urlsplit(robots_url).netloc)
        resp = self._client.get(robots_url)
        self.stats["requests"] += 1
        return resp.status_code, resp.text

    def close(self) -> None:
        self._client.close()

    def __enter__(self) -> PoliteClient:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def _backoff(self, attempt: int) -> float:
        delay = min(self.backoff_base**attempt, self.max_backoff)
        return min(delay * (1 + random.uniform(0, self.jitter)), self.max_backoff)

    def _check_robots(self, url: str, host: str) -> None:
        if not self.robots.allowed(url):
            if self.robots.unreachable(url):
                raise DisallowedByRobots(
                    f"robots.txt for {host} could not be read, so the host is left alone "
                    f"for now: {url}"
                )
            raise DisallowedByRobots(f"robots.txt disallows {url}")
        delay = self.robots.crawl_delay(url)
        if delay and delay > self.rate_limiter.interval_for(host):
            self.rate_limiter.per_host[host] = delay

    def get(
        self, url: str, params: Mapping[str, Any] | None = None, conditional: bool = True
    ) -> Response:
        """GET a URL. Returns ``not_modified=True`` when the server answers 304."""
        full_url = str(httpx.URL(url, params=dict(params))) if params else url
        host = urlsplit(full_url).netloc

        blocked_for = self._not_before.get(host, 0.0) - self._clock()
        if blocked_for > 0:
            raise FetchError(
                full_url,
                None,
                f"{host} asked us to wait; {blocked_for:.0f}s left before trying again",
                retry_after=blocked_for,
            )
        if self.respect_robots:
            self._check_robots(full_url, host)

        headers: dict[str, str] = {}
        if conditional and self.validator_cache is not None:
            etag, last_modified = self.validator_cache.get_validators(full_url)
            if etag:
                headers["If-None-Match"] = etag
            if last_modified:
                headers["If-Modified-Since"] = last_modified

        last_error: str = "unknown error"
        status: int | None = None
        for attempt in range(self.max_retries + 1):
            self.rate_limiter.wait(host)
            try:
                resp = self._client.get(full_url, headers=headers)
            except httpx.TransportError as exc:
                last_error, status = f"transport error: {exc}", None
            else:
                self.stats["requests"] += 1
                status = resp.status_code
                if status == 304:
                    self.stats["not_modified"] += 1
                    return Response(full_url, 304, "", not_modified=True)
                if 200 <= status < 300:
                    if self.validator_cache is not None:
                        self.validator_cache.set_validators(
                            full_url, resp.headers.get("ETag"), resp.headers.get("Last-Modified")
                        )
                    return Response(full_url, status, resp.text)
                if status not in RETRY_STATUSES:
                    raise FetchError(
                        full_url, status, "request failed", body=resp.text[:ERROR_BODY_LIMIT]
                    )
                last_error = f"HTTP {status}"
                if status in (429, 503):
                    self.rate_limiter.slow_down(host)
                wait = _retry_after_seconds(resp.headers.get("Retry-After"))
                if wait is not None and wait > self.max_retry_after:
                    self._not_before[host] = self._clock() + wait
                    raise FetchError(
                        full_url,
                        status,
                        f"{host} asked to wait {wait:.0f}s before retrying",
                        body=resp.text[:ERROR_BODY_LIMIT],
                        retry_after=wait,
                    )
                if wait is not None and attempt < self.max_retries:
                    self.stats["retries"] += 1
                    log.info("server asked us to wait %.1fs for %s", wait, host)
                    self._sleep(wait)
                    continue
            if attempt < self.max_retries:
                self.stats["retries"] += 1
                backoff = self._backoff(attempt)
                log.info("retrying %s in %.1fs (%s)", full_url, backoff, last_error)
                self._sleep(backoff)
        raise FetchError(full_url, status, f"giving up after retries: {last_error}")
