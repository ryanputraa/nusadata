"""A polite HTTP client: robots.txt, per-host pacing, retries and conditional GETs."""

from __future__ import annotations

import email.utils
import logging
import time
from collections.abc import Callable
from dataclasses import dataclass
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
RETRY_STATUSES = {429, 500, 502, 503, 504}


class DisallowedByRobots(RuntimeError):
    """Raised when robots.txt forbids fetching a URL."""


class FetchError(RuntimeError):
    """Raised when a request still fails after all retries."""

    def __init__(self, url: str, status: int | None, message: str) -> None:
        super().__init__(f"{message} ({url}, status={status})")
        self.url = url
        self.status = status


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
        import json

        return json.loads(self.text)


def _retry_after_seconds(value: str | None) -> float | None:
    if not value:
        return None
    value = value.strip()
    if value.isdigit():
        return float(value)
    try:
        parsed = email.utils.parsedate_to_datetime(value)
    except (TypeError, ValueError):
        return None
    return max(0.0, parsed.timestamp() - time.time())


class PoliteClient:
    """Wraps ``httpx.Client`` with the manners a public-data crawler should have."""

    def __init__(
        self,
        user_agent: str = DEFAULT_USER_AGENT,
        rate_limiter: HostRateLimiter | None = None,
        validator_cache: ValidatorCache | None = None,
        max_retries: int = 4,
        backoff_base: float = 1.5,
        timeout: float = 30.0,
        respect_robots: bool = True,
        transport: httpx.BaseTransport | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.user_agent = user_agent
        self.rate_limiter = rate_limiter or HostRateLimiter()
        self.validator_cache = validator_cache
        self.max_retries = max_retries
        self.backoff_base = backoff_base
        self.respect_robots = respect_robots
        self._sleep = sleep
        self._client = httpx.Client(
            headers={"User-Agent": user_agent, "Accept-Encoding": "gzip, deflate"},
            timeout=timeout,
            follow_redirects=True,
            transport=transport,
        )
        self.robots = RobotsPolicy(user_agent, self._fetch_robots)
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

    def get(
        self, url: str, params: dict[str, Any] | None = None, conditional: bool = True
    ) -> Response:
        """GET a URL. Returns ``not_modified=True`` when the server answers 304."""
        full_url = str(httpx.URL(url, params=params)) if params else url
        host = urlsplit(full_url).netloc

        if self.respect_robots:
            if not self.robots.allowed(full_url):
                if self.robots.unreachable(full_url):
                    raise DisallowedByRobots(
                        f"robots.txt for {host} could not be read, so the host is skipped "
                        f"this run: {full_url}"
                    )
                raise DisallowedByRobots(f"robots.txt disallows {full_url}")
            delay = self.robots.crawl_delay(full_url)
            if delay and delay > self.rate_limiter.interval_for(host):
                self.rate_limiter.per_host[host] = delay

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
                if resp.status_code == 304:
                    self.stats["not_modified"] += 1
                    return Response(full_url, 304, "", not_modified=True)
                if 200 <= resp.status_code < 300:
                    if self.validator_cache is not None:
                        self.validator_cache.set_validators(
                            full_url, resp.headers.get("ETag"), resp.headers.get("Last-Modified")
                        )
                    return Response(full_url, resp.status_code, resp.text)
                if resp.status_code not in RETRY_STATUSES:
                    raise FetchError(full_url, resp.status_code, "request failed")
                last_error = f"HTTP {resp.status_code}"
                if resp.status_code in (429, 503):
                    self.rate_limiter.slow_down(host)
                wait = _retry_after_seconds(resp.headers.get("Retry-After"))
                if wait is not None and attempt < self.max_retries:
                    self.stats["retries"] += 1
                    log.info("server asked us to wait %.1fs for %s", wait, host)
                    self._sleep(min(wait, 300))
                    continue
            if attempt < self.max_retries:
                self.stats["retries"] += 1
                backoff = self.backoff_base**attempt
                log.info("retrying %s in %.1fs (%s)", full_url, backoff, last_error)
                self._sleep(backoff)
        raise FetchError(full_url, status, f"giving up after retries: {last_error}")
