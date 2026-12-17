from __future__ import annotations

import threading

import httpx
import pytest

from rb_magpie.cache import CachingClient
from rb_magpie.http import FetchError

URL = "https://data.example.go.id/api/x.json"


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
def cached(client, clock) -> CachingClient:
    return CachingClient(client, ttls={"data.example.go.id": 60}, default_ttl=5, clock=clock)


def etag_route(server, body: str = '{"n": 1}', etag: str = '"v1"'):
    def handler(request: httpx.Request) -> httpx.Response:
        if request.headers.get("If-None-Match") == etag:
            return httpx.Response(304)
        return httpx.Response(200, text=body, headers={"ETag": etag})

    server.route("/api/x.json", handler)


def test_serves_fresh_answers_from_memory(server, cached, clock):
    server.json("/api/x.json", {"n": 1})
    assert cached.get(URL).json() == {"n": 1}
    clock.now += 59
    assert cached.get(URL).json() == {"n": 1}
    assert server.hits("/api/x.json") == 1
    assert cached.stats == {"hits": 1, "revalidated": 0, "fetched": 1}


def test_revalidates_stale_answers_and_keeps_the_body_on_304(server, cached, clock):
    etag_route(server)
    first = cached.get(URL)
    clock.now += 61
    again = cached.get(URL)
    assert again.json() == {"n": 1}
    assert again.status == 200 and not again.not_modified
    stale_check = server.requests[-1]
    assert stale_check.headers["If-None-Match"] == '"v1"'
    assert cached.stats["revalidated"] == 1
    assert again is first
    clock.now += 30  # the 304 made it fresh again
    cached.get(URL)
    assert server.hits("/api/x.json") == 2


def test_validators_are_only_sent_for_bodies_still_held(server, cached, clock):
    etag_route(server)
    cached.get(URL)
    cached.clear()
    cached.get(URL)
    assert "If-None-Match" not in server.requests[-1].headers


def test_refetches_when_the_entry_vanishes_before_a_304(server, cached, clock, monkeypatch):
    etag_route(server)
    cached.get(URL)
    clock.now += 61
    monkeypatch.setattr(cached, "_entry", lambda url: None)
    assert cached.get(URL).json() == {"n": 1}
    assert "If-None-Match" not in server.requests[-1].headers


def test_ttl_depends_on_the_host(server, cached, clock):
    server.json("/other.json", {"n": 2})
    other = "https://elsewhere.example/other.json"
    cached.get(other)
    clock.now += 6
    cached.get(other)
    assert server.hits("/other.json") == 2
    assert cached.ttl_for("elsewhere.example") == 5


def test_params_are_part_of_the_key(server, cached):
    server.json("/api/x.json", {"n": 1})
    cached.get(URL, params={"q": "a"})
    cached.get(URL, params={"q": "a"})
    cached.get(URL, params={"q": "b"})
    assert [r.url.params["q"] for r in server.requests if r.url.path == "/api/x.json"] == ["a", "b"]


def test_least_recently_used_entries_are_evicted(server, client, clock):
    server.json("/api/x.json", {})
    small = CachingClient(client, max_entries=2, clock=clock)
    for q in ("a", "b", "a", "c", "a", "b"):
        small.get(URL, params={"q": q})
    # a, b fetched; a hit; c evicts b; a hit; b fetched again
    assert [r.url.params["q"] for r in server.requests if r.url.path == "/api/x.json"] == [
        "a",
        "b",
        "c",
        "b",
    ]


def test_failures_are_not_cached(server, cached):
    server.route("/api/x.json", lambda r: httpx.Response(404, text="gone"))
    for _ in range(2):
        with pytest.raises(FetchError):
            cached.get(URL)
    assert server.hits("/api/x.json") == 2


def test_concurrent_callers_share_one_fetch(server, cached):
    server.json("/api/x.json", {"n": 1})
    results: list[object] = []

    def ask() -> None:
        results.append(cached.get(URL).json())

    threads = [threading.Thread(target=ask) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert results == [{"n": 1}] * 8
    assert server.hits("/api/x.json") == 1


def test_rejects_a_zero_size_cache(client):
    with pytest.raises(ValueError, match="max_entries"):
        CachingClient(client, max_entries=0)


def test_closes_the_underlying_client(client):
    with CachingClient(client) as c:
        assert c.client is client
    with pytest.raises(RuntimeError):
        client.get(URL)
