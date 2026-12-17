"""A short-lived response cache for interactive use.

The collectors fetch on a schedule and remember ETags in SQLite. An interactive caller,
such as the MCP server, may ask the same question several times a minute instead, so
:class:`CachingClient` keeps recent answers in memory and serves them until they go
stale. Once stale it revalidates with ``If-None-Match`` / ``If-Modified-Since`` and keeps
the stored body when the server answers 304, so a repeated question costs the publisher
at most one small request per freshness window.

Everything else (robots.txt, per-host spacing, retries, ``Retry-After``) is still done
by the :class:`~rb_magpie.http.PoliteClient` underneath.
"""

from __future__ import annotations

import threading
import time
from collections import OrderedDict
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

import httpx

from .http import FetchError, PoliteClient, Response

#: Seconds an answer stays fresh, by host. BMKG's quake feeds change within minutes of
#: an event; its forecasts are issued a few times a day.
DEFAULT_TTLS: dict[str, float] = {
    "data.bmkg.go.id": 60.0,
    "api.bmkg.go.id": 30 * 60.0,
}
DEFAULT_TTL = 10 * 60.0


@dataclass
class _Entry:
    expires: float
    response: Response
    etag: str | None
    last_modified: str | None


class CachingClient:
    """An :class:`~rb_magpie.http.HttpClient` with an in-memory, size-capped cache.

    Thread-safe: requests to one host are made one at a time, so concurrent callers
    asking for the same URL share one fetch instead of racing to the publisher.
    """

    def __init__(
        self,
        client: PoliteClient | None = None,
        *,
        ttls: Mapping[str, float] | None = None,
        default_ttl: float = DEFAULT_TTL,
        max_entries: int = 256,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if max_entries < 1:
            raise ValueError("max_entries must be at least 1")
        self.client = client or PoliteClient()
        # The cache supplies validators only for bodies it still holds, so a 304 can
        # always be answered from memory.
        self.client.validator_cache = self
        self.ttls = dict(DEFAULT_TTLS if ttls is None else ttls)
        self.default_ttl = default_ttl
        self.max_entries = max_entries
        self._clock = clock
        self._entries: OrderedDict[str, _Entry] = OrderedDict()
        self._new_validators: dict[str, tuple[str | None, str | None]] = {}
        self._lock = threading.Lock()
        self._host_locks: dict[str, threading.Lock] = {}
        self.stats = {"hits": 0, "revalidated": 0, "fetched": 0}

    # ValidatorCache, used by the PoliteClient underneath ---------------------------

    def get_validators(self, url: str) -> tuple[str | None, str | None]:
        with self._lock:
            entry = self._entries.get(url)
            return (entry.etag, entry.last_modified) if entry else (None, None)

    def set_validators(self, url: str, etag: str | None, last_modified: str | None) -> None:
        with self._lock:
            self._new_validators[url] = (etag, last_modified)

    # HttpClient --------------------------------------------------------------------

    def ttl_for(self, host: str) -> float:
        return self.ttls.get(host, self.default_ttl)

    def _host_lock(self, host: str) -> threading.Lock:
        with self._lock:
            return self._host_locks.setdefault(host, threading.Lock())

    def _entry(self, url: str) -> _Entry | None:
        with self._lock:
            return self._entries.get(url)

    def _fresh(self, url: str) -> Response | None:
        with self._lock:
            entry = self._entries.get(url)
            if entry is None or entry.expires <= self._clock():
                return None
            self._entries.move_to_end(url)
            self.stats["hits"] += 1
            return entry.response

    def get(
        self, url: str, params: Mapping[str, Any] | None = None, conditional: bool = True
    ) -> Response:
        """GET through the cache. ``conditional`` is accepted for compatibility: the cache
        always revalidates what it holds and never returns a bare 304 to the caller."""
        full_url = str(httpx.URL(url, params=dict(params))) if params else url
        host = urlsplit(full_url).netloc
        cached = self._fresh(full_url)
        if cached is not None:
            return cached
        with self._host_lock(host):
            cached = self._fresh(full_url)  # another thread may have fetched it meanwhile
            if cached is not None:
                return cached
            response = self.client.get(full_url, conditional=True)
            if response.not_modified and self._entry(full_url) is None:
                # Evicted (by another host's insert) between sending validators and the 304.
                response = self.client.get(full_url, conditional=False)
            expires = self._clock() + self.ttl_for(host)
            with self._lock:
                validators = self._new_validators.pop(full_url, (None, None))
                entry = self._entries.get(full_url)
                if response.not_modified:
                    if entry is None:  # pragma: no cover - a second eviction race
                        raise FetchError(full_url, 304, "not modified, but nothing cached")
                    entry.expires = expires
                    self._entries.move_to_end(full_url)
                    self.stats["revalidated"] += 1
                    return entry.response
                self._entries[full_url] = _Entry(expires, response, *validators)
                self._entries.move_to_end(full_url)
                while len(self._entries) > self.max_entries:
                    self._entries.popitem(last=False)
                self.stats["fetched"] += 1
                return response

    def clear(self) -> None:
        with self._lock:
            self._entries.clear()
            self._new_validators.clear()

    def close(self) -> None:
        self.client.close()

    def __enter__(self) -> CachingClient:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()
