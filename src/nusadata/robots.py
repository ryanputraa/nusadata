"""robots.txt handling, cached per host."""

from __future__ import annotations

import time
import urllib.robotparser
from collections.abc import Callable
from urllib.parse import urlsplit

#: RFC 9309 asks crawlers not to use a cached robots.txt for more than 24 hours.
MAX_AGE = 24 * 3600.0
#: How long a host whose robots.txt could not be read is left alone before asking again.
RETRY_UNREACHABLE = 10 * 60.0


class RobotsPolicy:
    """Decides whether a URL may be fetched, based on the host's robots.txt.

    ``fetch_text`` receives the robots.txt URL and returns ``(status_code, body)``.
    Following the conventions most crawlers use (and RFC 9309):

    * 2xx: obey the file.
    * 4xx (including 404): no restrictions, except 429.
    * 429, 5xx or a network error: treat the whole host as disallowed. A 429 says the
      server is overloaded, not that the file is missing.

    A file is re-read after ``max_age`` seconds, and a host whose file could not be read
    is tried again after ``retry_unreachable`` seconds, so long-running processes
    (``watch``, the MCP server) neither follow a stale file nor shun a host for good
    after one bad answer.
    """

    def __init__(
        self,
        user_agent: str,
        fetch_text: Callable[[str], tuple[int, str]],
        max_age: float = MAX_AGE,
        retry_unreachable: float = RETRY_UNREACHABLE,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.user_agent = user_agent
        self._fetch_text = fetch_text
        self.max_age = max_age
        self.retry_unreachable = retry_unreachable
        self._clock = clock
        self._parsers: dict[str, urllib.robotparser.RobotFileParser | None] = {}
        self._expires: dict[str, float] = {}
        self._crawl_delay: dict[str, float | None] = {}

    @staticmethod
    def _origin(url: str) -> str:
        parts = urlsplit(url)
        return f"{parts.scheme}://{parts.netloc}"

    def _load(self, origin: str) -> urllib.robotparser.RobotFileParser | None:
        if origin in self._parsers and self._clock() < self._expires[origin]:
            return self._parsers[origin]
        robots_url = f"{origin}/robots.txt"
        parser: urllib.robotparser.RobotFileParser | None
        parser = urllib.robotparser.RobotFileParser(robots_url)
        try:
            status, body = self._fetch_text(robots_url)
        except Exception:  # network failure: be conservative
            status, body = 503, ""
        if 200 <= status < 300:
            parser.parse(body.splitlines())
        elif 400 <= status < 500 and status != 429:
            parser.parse([])  # no robots.txt means no restrictions
        else:
            parser = None  # unknown state: disallow everything for a while
        self._parsers[origin] = parser
        self._expires[origin] = self._clock() + (
            self.max_age if parser is not None else self.retry_unreachable
        )
        self._crawl_delay[origin] = (
            float(parser.crawl_delay(self.user_agent) or 0) or None if parser else None
        )
        return parser

    def unreachable(self, url: str) -> bool:
        """True when robots.txt could not be read (5xx or network error) for this host."""
        return self._load(self._origin(url)) is None

    def allowed(self, url: str) -> bool:
        parser = self._load(self._origin(url))
        if parser is None:
            return False
        return parser.can_fetch(self.user_agent, url)

    def crawl_delay(self, url: str) -> float | None:
        origin = self._origin(url)
        self._load(origin)
        return self._crawl_delay.get(origin)
