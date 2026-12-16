from __future__ import annotations

import email.utils
from datetime import UTC, datetime, timedelta

import httpx
import pytest

from nusadata.http import DisallowedByRobots, FetchError, PoliteClient, _retry_after_seconds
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
    # a robots.txt that answers 5xx means "unknown", so the host is left alone for now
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


def test_robots_is_reread_after_a_day(server, sleeps):
    now = [0.0]
    c = PoliteClient(
        rate_limiter=HostRateLimiter(0, sleep=sleeps.append),
        transport=httpx.MockTransport(server.handle),
        sleep=sleeps.append,
        clock=lambda: now[0],
    )
    server.json("/a.json", {})
    c.get("https://example.go.id/a.json")
    now[0] += 23 * 3600
    c.get("https://example.go.id/a.json")
    assert server.hits("/robots.txt") == 1
    server.robots = "User-agent: *\nDisallow: /a.json\n"
    now[0] += 2 * 3600
    with pytest.raises(DisallowedByRobots, match="disallows"):
        c.get("https://example.go.id/a.json")
    assert server.hits("/robots.txt") == 2
    c.close()


def test_unreadable_robots_is_tried_again_later(server, sleeps):
    # One bad answer must not shun a host for the life of a long-running process.
    now = [0.0]
    answers = [httpx.Response(503), httpx.Response(200, text="User-agent: *\nAllow: /\n")]

    def handle(request):
        if request.url.path == "/robots.txt":
            return answers.pop(0)
        return server.handle(request)

    c = PoliteClient(
        rate_limiter=HostRateLimiter(0, sleep=sleeps.append),
        transport=httpx.MockTransport(handle),
        sleep=sleeps.append,
        clock=lambda: now[0],
    )
    server.json("/a.json", {"ok": True})
    with pytest.raises(DisallowedByRobots, match="could not be read"):
        c.get("https://example.go.id/a.json")
    now[0] += 60
    with pytest.raises(DisallowedByRobots):  # still within the wait, so not asked again
        c.get("https://example.go.id/a.json")
    now[0] += 600
    assert c.get("https://example.go.id/a.json").json() == {"ok": True}
    assert answers == []
    c.close()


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


def test_long_retry_after_gives_up_and_blocks_the_host(server, sleeps):
    clock = {"now": 1000.0}
    server.route(
        "/busy.json", lambda r: httpx.Response(503, headers={"Retry-After": "3600"}, text="")
    )
    server.json("/other.json", {})
    c = PoliteClient(
        rate_limiter=HostRateLimiter(0, sleep=sleeps.append),
        transport=httpx.MockTransport(server.handle),
        sleep=sleeps.append,
        max_retry_after=60,
        clock=lambda: clock["now"],
    )
    with pytest.raises(FetchError, match="asked to wait 3600s") as info:
        c.get("https://example.go.id/busy.json")
    assert info.value.status == 503
    assert server.hits("/busy.json") == 1  # no retry before the server said we could
    assert sleeps == []
    # the whole host is left alone until then, without sending anything
    with pytest.raises(FetchError, match="wait"):
        c.get("https://example.go.id/other.json")
    assert server.hits("/other.json") == 0
    clock["now"] += 3601
    assert c.get("https://example.go.id/other.json").json() == {}
    c.close()


def test_retry_after_http_date(server, client, sleeps):
    calls = {"n": 0}

    def limited(request):
        calls["n"] += 1
        if calls["n"] == 1:
            when = email.utils.format_datetime(datetime.now(UTC) + timedelta(seconds=30))
            return httpx.Response(429, headers={"Retry-After": when})
        return httpx.Response(200, json={})

    server.route("/limited.json", limited)
    client.get("https://example.go.id/limited.json")
    assert 25 < sleeps[0] <= 30


@pytest.mark.parametrize(
    ("value", "expected"),
    [("120", 120.0), (" 5 ", 5.0), ("soon", None), ("", None), (None, None), ("-3", None)],
)
def test_retry_after_parsing(value, expected):
    assert _retry_after_seconds(value) == expected


def test_retry_after_date_without_zone_is_utc():
    past = "Thu, 01 Jan 2015 00:00:00 -0000"
    assert _retry_after_seconds(past) == 0.0


def test_invalid_json_is_a_fetch_error(server, client):
    server.route("/page", lambda r: httpx.Response(200, text="<html>maintenance</html>"))
    with pytest.raises(FetchError, match="not valid JSON"):
        client.get("https://example.go.id/page").json()


def test_client_error_keeps_the_body(server, client):
    server.route("/api", lambda r: httpx.Response(409, json={"error": {"message": "bad q"}}))
    with pytest.raises(FetchError) as info:
        client.get("https://example.go.id/api")
    assert info.value.status == 409
    assert "bad q" in info.value.body


def test_robots_429_is_not_read_as_allow_all(server, sleeps):
    def handle(request):
        if request.url.path == "/robots.txt":
            return httpx.Response(429)
        return server.handle(request)

    c = PoliteClient(
        rate_limiter=HostRateLimiter(0, sleep=sleeps.append),
        transport=httpx.MockTransport(handle),
        sleep=sleeps.append,
    )
    with pytest.raises(DisallowedByRobots, match="could not be read"):
        c.get("https://example.go.id/data.json")
    c.close()


def test_backoff_is_capped_and_jittered(server, sleeps):
    server.route("/down.json", lambda r: httpx.Response(500))
    c = PoliteClient(
        rate_limiter=HostRateLimiter(0, sleep=sleeps.append),
        transport=httpx.MockTransport(server.handle),
        sleep=sleeps.append,
        max_retries=6,
        backoff_base=10,
        max_backoff=30,
        jitter=0.5,
    )
    with pytest.raises(FetchError):
        c.get("https://example.go.id/down.json")
    assert len(sleeps) == 6
    assert sleeps[0] >= 1
    assert all(s <= 30 for s in sleeps)
    c.close()


def test_validators_are_cleared_when_the_server_drops_them(server, store):
    responses = iter(
        [
            httpx.Response(200, json={"v": 1}, headers={"ETag": '"v1"'}),
            httpx.Response(200, json={"v": 2}),
        ]
    )
    server.route("/feed.json", lambda r: next(responses))
    c = PoliteClient(
        rate_limiter=HostRateLimiter(0, sleep=lambda s: None),
        validator_cache=store,
        transport=httpx.MockTransport(server.handle),
        sleep=lambda s: None,
    )
    c.get("https://example.go.id/feed.json")
    assert store.get_validators("https://example.go.id/feed.json") == ('"v1"', None)
    c.get("https://example.go.id/feed.json")
    assert store.get_validators("https://example.go.id/feed.json") == (None, None)
    c.close()
