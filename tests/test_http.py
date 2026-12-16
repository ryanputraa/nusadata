from __future__ import annotations

import httpx
import pytest

from nusadata.http import DisallowedByRobots, FetchError, PoliteClient
from nusadata.ratelimit import HostRateLimiter


def test_blocks_disallowed_paths(server, client):
    server.robots = "User-agent: *\nDisallow: /private\n"
    server.json("/private/data.json", {"ok": True})
    with pytest.raises(DisallowedByRobots):
        client.get("https://example.go.id/private/data.json")
    assert server.hits("/private/data.json") == 0


def test_missing_robots_means_allowed(server, client):
    server.robots = None
    server.json("/data.json", {"ok": True})
    assert client.get("https://example.go.id/data.json").json() == {"ok": True}


def test_robots_server_error_blocks_host(server, client):
    # a robots.txt that answers 5xx means "unknown", so the host is skipped this run
    original = server.handle

    def handle(request):
        if request.url.path == "/robots.txt":
            return httpx.Response(503)
        return original(request)

    c = PoliteClient(
        rate_limiter=HostRateLimiter(0, sleep=lambda s: None),
        transport=httpx.MockTransport(handle),
        sleep=lambda s: None,
    )
    server.json("/data.json", {"ok": True})
    with pytest.raises(DisallowedByRobots):
        c.get("https://example.go.id/data.json")
    c.close()


def test_robots_fetched_once_per_host(server, client):
    server.json("/a.json", {})
    server.json("/b.json", {})
    client.get("https://example.go.id/a.json")
    client.get("https://example.go.id/b.json")
    assert server.hits("/robots.txt") == 1


def test_crawl_delay_is_honoured(server, client):
    server.robots = "User-agent: *\nCrawl-delay: 7\n"
    server.json("/a.json", {})
    client.get("https://example.go.id/a.json")
    assert client.rate_limiter.interval_for("example.go.id") == 7


def test_retries_then_succeeds(server, client, sleeps):
    calls = {"n": 0}

    def flaky(request):
        calls["n"] += 1
        if calls["n"] < 3:
            return httpx.Response(502)
        return httpx.Response(200, json={"ok": True})

    server.route("/flaky.json", flaky)
    assert client.get("https://example.go.id/flaky.json").json() == {"ok": True}
    assert calls["n"] == 3
    assert sleeps == [1, 2]  # exponential backoff 2**0, 2**1
    assert client.stats["retries"] == 2


def test_retry_after_header_and_slowdown(server, client, sleeps):
    calls = {"n": 0}

    def limited(request):
        calls["n"] += 1
        if calls["n"] == 1:
            return httpx.Response(429, headers={"Retry-After": "12"})
        return httpx.Response(200, json={})

    server.route("/limited.json", limited)
    client.get("https://example.go.id/limited.json")
    assert 12 in sleeps
    assert client.rate_limiter.interval_for("example.go.id") >= 1.0


def test_gives_up_after_max_retries(server, client):
    server.route("/down.json", lambda r: httpx.Response(500))
    with pytest.raises(FetchError) as info:
        client.get("https://example.go.id/down.json")
    assert info.value.status == 500
    assert server.hits("/down.json") == client.max_retries + 1


def test_client_errors_are_not_retried(server, client):
    server.route("/gone.json", lambda r: httpx.Response(404))
    with pytest.raises(FetchError):
        client.get("https://example.go.id/gone.json")
    assert server.hits("/gone.json") == 1


def test_conditional_get_uses_stored_etag(server, store):
    def handler(request):
        if request.headers.get("If-None-Match") == '"v1"':
            return httpx.Response(304)
        return httpx.Response(200, json={"v": 1}, headers={"ETag": '"v1"'})

    server.route("/feed.json", handler)
    c = PoliteClient(
        rate_limiter=HostRateLimiter(0, sleep=lambda s: None),
        validator_cache=store,
        transport=httpx.MockTransport(server.handle),
        sleep=lambda s: None,
    )
    first = c.get("https://example.go.id/feed.json")
    second = c.get("https://example.go.id/feed.json")
    c.close()
    assert first.json() == {"v": 1}
    assert second.not_modified
    assert c.stats["not_modified"] == 1


def test_user_agent_identifies_the_tool(server, client):
    server.json("/a.json", {})
    client.get("https://example.go.id/a.json")
    assert server.requests[-1].headers["User-Agent"].startswith("nusadata/")


def test_disallowed_message_explains_reason(server, client):
    server.robots = "User-agent: *\nDisallow: /\n"
    with pytest.raises(DisallowedByRobots, match=r"robots\.txt disallows"):
        client.get("https://example.go.id/x.json")
