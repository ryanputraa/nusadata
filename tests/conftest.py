from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path

import httpx
import pytest

from rb_magpie.http import PoliteClient
from rb_magpie.ratelimit import HostRateLimiter
from rb_magpie.store import Store

FIXTURES = Path(__file__).parent / "fixtures"


def load(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


class FakeServer:
    """Routes requests to handlers keyed by path; records every request it sees."""

    def __init__(self) -> None:
        self.routes: dict[str, Callable[[httpx.Request], httpx.Response]] = {}
        self.requests: list[httpx.Request] = []
        self.robots = "User-agent: *\nAllow: /\n"

    def route(self, path: str, handler: Callable[[httpx.Request], httpx.Response]) -> None:
        self.routes[path] = handler

    def json(self, path: str, body: str | dict, headers: dict | None = None) -> None:
        text = body if isinstance(body, str) else json.dumps(body)
        self.route(path, lambda req: httpx.Response(200, text=text, headers=headers or {}))

    def handle(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if request.url.path == "/robots.txt":
            if self.robots is None:
                return httpx.Response(404)
            return httpx.Response(200, text=self.robots)
        handler = self.routes.get(request.url.path)
        if handler is None:
            return httpx.Response(404, text="not found")
        return handler(request)

    def hits(self, path: str) -> int:
        return sum(1 for r in self.requests if r.url.path == path)


@pytest.fixture
def server() -> FakeServer:
    return FakeServer()


@pytest.fixture
def sleeps() -> list[float]:
    return []


@pytest.fixture
def client(server: FakeServer, sleeps: list[float]) -> PoliteClient:
    def fake_sleep(seconds: float) -> None:
        sleeps.append(seconds)

    limiter = HostRateLimiter(default_interval=0, sleep=fake_sleep)
    c = PoliteClient(
        rate_limiter=limiter,
        transport=httpx.MockTransport(server.handle),
        sleep=fake_sleep,
        backoff_base=2,
        jitter=0,
    )
    yield c
    c.close()


@pytest.fixture
def store() -> Store:
    s = Store(":memory:")
    yield s
    s.close()
