"""Per-host rate limiting.

Each host gets a minimum interval between requests. BMKG, for example, documents a
limit of 60 requests per minute per IP for its public weather API, so the default
interval of one second keeps us comfortably inside it.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable


class HostRateLimiter:
    """Enforces a minimum delay between requests to the same host.

    ``clock`` and ``sleep`` are injectable so tests run instantly.
    """

    def __init__(
        self,
        default_interval: float = 1.0,
        per_host: dict[str, float] | None = None,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        if default_interval < 0:
            raise ValueError("default_interval must be >= 0")
        self.default_interval = default_interval
        self.per_host = dict(per_host or {})
        self._clock = clock
        self._sleep = sleep
        self._last: dict[str, float] = {}
        self._lock = threading.Lock()

    def interval_for(self, host: str) -> float:
        return self.per_host.get(host, self.default_interval)

    def slow_down(self, host: str, factor: float = 2.0, ceiling: float = 60.0) -> float:
        """Back off a host after it signals overload (HTTP 429/503). Returns the new interval."""
        with self._lock:
            current = max(self.interval_for(host), 0.5)
            new = min(current * factor, ceiling)
            self.per_host[host] = new
            return new

    def wait(self, host: str) -> float:
        """Block until a request to ``host`` is allowed. Returns seconds slept."""
        with self._lock:
            now = self._clock()
            last = self._last.get(host)
            delay = 0.0
            if last is not None:
                delay = max(0.0, last + self.interval_for(host) - now)
            self._last[host] = now + delay
        if delay > 0:
            self._sleep(delay)
        return delay
