from __future__ import annotations

import argparse
import sys
from datetime import UTC, datetime

import httpx
import pytest
from conftest import load

pytest.importorskip("mcp")

from mcp import Client, StdioServerParameters

import rb_magpie
from rb_magpie import cli, mcp_server
from rb_magpie.cache import CachingClient
from rb_magpie.http import FetchError
from rb_magpie.mcp_server import build_server, clip, configured_portals, describe
from rb_magpie.store import Store

NOW = datetime(2026, 12, 12, 7, 30, tzinfo=UTC)
TEWS = "/DataMKG/TEWS/"
FORECAST = "/publik/prakiraan-cuaca"
SEARCH = "/api/3/action/package_search"
SHOW = "/api/3/action/package_show"

REMOTE_TOOLS = {
    "latest_earthquake",
    "recent_earthquakes",
    "weather_forecast",
    "search_datasets",
    "get_dataset",
}
LOCAL_TOOLS = {"list_portals", "rupiah_in_words", "calculate_ppn", "check_npwp"}


@pytest.fixture
def web(server):
    for feed in ("autogempa", "gempaterkini", "gempadirasakan"):
        server.json(f"{TEWS}{feed}.json", load(f"{feed}.json"))
    server.json(FORECAST, load("prakiraan_cuaca_day.json"))
    server.json(SEARCH, load("package_search.json"))
    return server


@pytest.fixture
def app(web, client):
    return build_server(CachingClient(client), now=lambda: NOW)


async def call(app, name, args=None):
    async with Client(app) as session:
        return await session.call_tool(name, args or {})


async def test_lists_every_tool_as_read_only(app):
    async with Client(app) as session:
        tools = {t.name: t for t in (await session.list_tools()).tools}
    assert set(tools) == REMOTE_TOOLS | LOCAL_TOOLS
    assert all(t.annotations.read_only_hint for t in tools.values())
    assert all(tools[n].annotations.open_world_hint for n in REMOTE_TOOLS)
    assert not any(tools[n].annotations.open_world_hint for n in LOCAL_TOOLS)
    assert tools["weather_forecast"].output_schema is not None


async def test_latest_earthquake(app):
    r = await call(app, "latest_earthquake")
    assert not r.is_error
    quake = r.structured_content["earthquake"]
    assert quake["magnitude"] == 4.8
    assert quake["occurred_at"] == "2026-12-12T03:21:33+00:00"
    assert quake["local_zone"] == "WIB"
    assert quake["shakemap_url"].startswith("https://data.bmkg.go.id/DataMKG/TEWS/")
    assert r.structured_content["attribution"].startswith("Sumber data: BMKG")


async def test_latest_earthquake_with_an_empty_feed(app, web):
    web.json(f"{TEWS}autogempa.json", {"Infogempa": {}})
    r = await call(app, "latest_earthquake")
    assert r.structured_content["earthquake"] is None


async def test_recent_earthquakes_filters_and_sorts(app):
    r = await call(app, "recent_earthquakes")
    data = r.structured_content
    assert data["feed"] == "recent_m5"
    assert [q["magnitude"] for q in data["earthquakes"]] == [5.6, 5.1]  # newest first

    r = await call(app, "recent_earthquakes", {"min_magnitude": 5.2})
    assert r.structured_content["count"] == 1

    # Matched on a place where it was felt, not on the region text.
    r = await call(app, "recent_earthquakes", {"feed": "felt", "region_contains": " jayapura "})
    assert [q["region"] for q in r.structured_content["earthquakes"]] == [
        "112 km BaratDaya Kab. Mamberamo Raya"
    ]


async def test_recent_earthquakes_rejects_unknown_feeds(app, web):
    r = await call(app, "recent_earthquakes", {"feed": "latest"})
    assert r.is_error
    assert web.hits(f"{TEWS}autogempa.json") == 0


async def test_quake_feeds_are_cached_between_calls(app, web):
    await call(app, "latest_earthquake")
    await call(app, "latest_earthquake")
    assert web.hits(f"{TEWS}autogempa.json") == 1


async def test_weather_forecast_starts_with_the_running_slot(app, web):
    r = await call(app, "weather_forecast", {"adm4": " 31.71.03.1001 ", "hours": 9})
    data = r.structured_content
    assert (data["village"], data["district"]) == ("Gunung Sahari Selatan", "Kemayoran")
    # The 06:00 UTC slot is still running at 07:30 UTC.
    assert [s["local_datetime"] for s in data["slots"]] == [
        "2026-12-12T13:00:00+07:00",
        "2026-12-12T16:00:00+07:00",
        "2026-12-12T19:00:00+07:00",
    ]
    assert data["slots"][2]["weather_en"] == "Heavy Rain"
    assert data["slots"][2]["precipitation_mm"] == 12.6
    assert data["slots"][0]["local_zone"] == "WIB"
    assert "BMKG" in data["attribution"]
    [req] = [q for q in web.requests if q.url.path == FORECAST]
    assert req.url.params["adm4"] == "31.71.03.1001"


async def test_weather_rejects_bad_codes_without_fetching(app, web):
    r = await call(app, "weather_forecast", {"adm4": "Jakarta"})
    assert r.is_error
    assert "NN.NN.NN.NNNN" in r.content[0].text
    assert web.hits(FORECAST) == 0


async def test_weather_reports_an_expired_or_empty_forecast(web, client):
    late = build_server(CachingClient(client), now=lambda: datetime(2026, 12, 20, tzinfo=UTC))
    r = await call(late, "weather_forecast", {"adm4": "31.71.03.1001"})
    assert r.is_error and "no current forecast" in r.content[0].text

    web.json(FORECAST, {"lokasi": {}, "data": []})
    app = build_server(CachingClient(client), now=lambda: NOW)
    r = await call(app, "weather_forecast", {"adm4": "31.71.03.1002"})
    assert r.is_error and "village" in r.content[0].text


async def test_search_and_get_dataset(app, web):
    r = await call(app, "search_datasets", {"portal": "Kaltim", "query": "penduduk", "rows": 5})
    data = r.structured_content
    assert (data["portal"], data["total"]) == ("kaltim", 2)
    first = data["datasets"][0]
    assert first["description"] == "Data jumlah penduduk menurut kecamatan dan jenis kelamin."
    assert first["resources"][0]["format"] == "CSV"
    assert first["url"] == "https://data.kaltimprov.go.id/dataset/jumlah-penduduk-per-kecamatan"
    [req] = [q for q in web.requests if q.url.path == SEARCH]
    assert req.url.host == "data.kaltimprov.go.id"
    assert (req.url.params["q"], req.url.params["rows"]) == ("penduduk", "5")

    web.json(SHOW, {"success": True, "result": {"id": "a1b2", "name": "x", "title": "X"}})
    r = await call(app, "get_dataset", {"portal": "kaltim", "dataset": "x"})
    assert r.structured_content["title"] == "X"

    web.json(SHOW, {"success": False, "error": {"message": "Not found"}})
    r = await call(app, "get_dataset", {"portal": "kaltim", "dataset": "nope"})
    assert r.is_error and "Not found" in r.content[0].text


async def test_ckan_404_messages_are_passed_on(app, web):
    body = '{"success": false, "error": {"__type": "Not Found Error", "message": "Not found"}}'
    web.route(SHOW, lambda req: httpx.Response(404, text=body))
    r = await call(app, "get_dataset", {"portal": "kaltim", "dataset": "gone"})
    assert r.is_error and "kaltim: Not Found Error: Not found" in r.content[0].text


async def test_unknown_portal_lists_the_known_ones_without_fetching(app, web):
    r = await call(app, "search_datasets", {"portal": "https://evil.example", "query": "x"})
    assert r.is_error and "kaltim" in r.content[0].text
    assert web.requests == []


async def test_list_portals(web, client):
    app = build_server(CachingClient(client), portals={"jabar": "https://opendata.jabarprov.go.id"})
    r = await call(app, "list_portals")
    assert r.structured_content["result"] == [
        {"name": "jabar", "url": "https://opendata.jabarprov.go.id"}
    ]


def test_operators_can_add_portals():
    env = {"MAGPIE_CKAN_PORTALS": "jabar=https://opendata.jabarprov.go.id/, bad=http://x"}
    portals = configured_portals(["solo=https://data.surakarta.go.id"], env=env)
    assert portals["jabar"] == "https://opendata.jabarprov.go.id"
    assert portals["solo"] == "https://data.surakarta.go.id"
    assert "bad" not in portals and "kaltim" in portals


async def test_source_errors_become_tool_errors(app, web):
    web.route(f"{TEWS}autogempa.json", lambda req: httpx.Response(503))
    r = await call(app, "latest_earthquake")
    assert r.is_error and "data.bmkg.go.id answered HTTP 503" in r.content[0].text


async def test_robots_refusals_become_tool_errors(app, web):
    web.robots = "User-agent: *\nDisallow: /DataMKG/\n"
    r = await call(app, "recent_earthquakes")
    assert r.is_error and "robots.txt disallows" in r.content[0].text


@pytest.mark.parametrize(
    ("error", "message"),
    [
        (FetchError("https://h.example/x", 404, "request failed"), "h.example: not found"),
        (FetchError("https://h.example/x", 429, "giving up"), "limiting requests; try again in a"),
        (FetchError("https://h.example/x", 429, "wait", retry_after=300), "about 300s"),
        (FetchError("https://h.example/x", None, "transport error: boom"), "could not reach"),
        (ValueError("plain"), "plain"),
    ],
)
def test_describe(error, message):
    assert message in describe(error)


def test_clip_strips_html_and_shortens():
    assert clip("<p>Satu   dua</p>\n<b>tiga</b>", 100) == "Satu dua tiga"
    assert clip("abcdefghij", 5) == "abcd…"
    assert clip(None, 5) == ""


async def test_money_tools(app):
    r = await call(app, "calculate_ppn", {"amount": 7500000})
    assert (r.structured_content["price"], r.structured_content["total"]) == ("7500000", "8325000")
    r = await call(app, "calculate_ppn", {"amount": "lots"})
    assert r.is_error
    r = await call(app, "rupiah_in_words", {"amount": "1000"})
    assert r.structured_content == {
        "amount": "1000",
        "formatted": "Rp 1.000",
        "words": "seribu rupiah",
    }
    r = await call(app, "rupiah_in_words", {"amount": "lots"})
    assert r.is_error and "lots" in r.content[0].text
    r = await call(app, "check_npwp", {"npwp": "01.234.567.8-901.000"})
    assert r.structured_content["valid_format"] is True


async def test_prompt(app):
    async with Client(app) as session:
        prompt = await session.get_prompt("earthquake_briefing", {"area": "Sulawesi"})
    text = prompt.messages[0].content.text
    assert "Sulawesi" in text and "recent_m5" in text


async def test_collected_records_reads_the_local_database(tmp_path, client):
    db = tmp_path / "n.db"
    with Store(db) as store:
        store.upsert(
            "bmkg-quakes",
            [
                {"id": "a", "occurred_at": "2026-12-01T00:00:00+00:00", "magnitude": 5.0},
                {"id": "b", "occurred_at": "2026-12-10T00:00:00+00:00", "magnitude": 4.0},
            ],
        )
    app = build_server(CachingClient(client), db=db)
    r = await call(app, "collected_records", {"source": "bmkg-quakes", "since": "2026-12-05"})
    assert r.structured_content["count"] == 1
    assert r.structured_content["records"][0]["id"] == "b"

    r = await call(app, "collected_records", {"source": "bmkg-quakes", "since": "yesterday"})
    assert r.is_error and "invalid time" in r.content[0].text

    missing = build_server(CachingClient(client), db=tmp_path / "missing.db")
    r = await call(missing, "collected_records", {"source": "ckan"})
    assert r.is_error and "magpie collect ckan" in r.content[0].text


def test_default_client_is_cached_and_paced():
    client = mcp_server.default_client("test-agent/1")
    try:
        assert isinstance(client, CachingClient)
        assert client.client.validator_cache is client
        assert client.client.user_agent == "test-agent/1"
        assert client.client.rate_limiter.interval_for("api.bmkg.go.id") == 1.1
        assert client.client.max_retry_after <= 10
    finally:
        client.close()


class FakeServer:
    def __init__(self) -> None:
        self.runs: list[tuple[object, ...]] = []

    def run(self, *args: object, **kwargs: object) -> None:
        self.runs.append((*args, *sorted(kwargs.items())))


@pytest.fixture
def fake_run(monkeypatch):
    built: list[dict] = []
    fake = FakeServer()

    def fake_build(client, **kwargs):
        built.append(kwargs)
        client.close()
        return fake

    monkeypatch.setattr(mcp_server, "build_server", fake_build)
    return built, fake


def test_cli_mcp_command_starts_the_server(fake_run, tmp_path, monkeypatch):
    built, fake = fake_run
    monkeypatch.setenv("MAGPIE_CKAN_PORTALS", "")
    db = str(tmp_path / "x.db")
    assert (
        cli.main(["--db", db, "mcp", "--ckan-portal", "jabar=https://opendata.jabarprov.go.id"])
        == 0
    )
    assert fake.runs == [("stdio",)]
    assert built[0]["db"] == db
    assert built[0]["portals"]["jabar"] == "https://opendata.jabarprov.go.id"

    assert mcp_server.main(["--transport", "streamable-http", "--port", "9000"]) == 0
    assert fake.runs[-1] == ("streamable-http", ("host", "127.0.0.1"), ("port", 9000))


def test_bad_portal_options_are_usage_errors(fake_run, capsys):
    assert cli.main(["mcp", "--ckan-portal", "jabar=http://insecure"]) == 2
    assert "--ckan-portal expects name=https://host" in capsys.readouterr().err
    with pytest.raises(SystemExit) as exc:
        mcp_server.main(["--ckan-portal", "nope"])
    assert exc.value.code == 2


def test_cli_mcp_explains_the_missing_extra(monkeypatch, capsys):
    monkeypatch.delitem(sys.modules, "rb_magpie.mcp_server")
    monkeypatch.delattr(rb_magpie, "mcp_server")
    for name in list(sys.modules):
        if name == "mcp" or name.startswith("mcp."):
            monkeypatch.setitem(sys.modules, name, None)
    assert cli.main(["mcp"]) == 1
    assert 'pip install "rb-magpie[mcp]"' in capsys.readouterr().err


def test_cli_mcp_does_not_hide_other_import_errors(monkeypatch):
    monkeypatch.delitem(sys.modules, "rb_magpie.mcp_server")
    monkeypatch.delattr(rb_magpie, "mcp_server")
    monkeypatch.setitem(sys.modules, "rb_magpie.cache", None)
    with pytest.raises(ImportError):
        cli.cmd_mcp(argparse.Namespace())


@pytest.mark.parametrize(
    "args",
    [["-m", "rb_magpie.mcp_server"], ["-m", "rb_magpie", "mcp"]],
    ids=["magpie-mcp", "magpie mcp"],
)
async def test_runs_over_stdio(args, tmp_path):
    params = StdioServerParameters(
        command=sys.executable, args=[*args, "--db", str(tmp_path / "none.db")]
    )
    async with Client(params) as session:
        names = {t.name for t in (await session.list_tools()).tools}
        r = await session.call_tool("rupiah_in_words", {"amount": 2500})
    assert names == REMOTE_TOOLS | LOCAL_TOOLS | {"collected_records"}
    assert r.structured_content["words"] == "dua ribu lima ratus rupiah"
