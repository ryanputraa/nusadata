from __future__ import annotations

import io
import json

import httpx
import pytest
from conftest import load

from rb_magpie.export import to_csv_string, to_geojson, write_geojson, write_jsonl
from rb_magpie.http import PoliteClient
from rb_magpie.pipeline import run_source
from rb_magpie.ratelimit import HostRateLimiter
from rb_magpie.sources import get_source


def test_upsert_counts(store):
    r = store.upsert("s", [{"id": 1, "v": "a"}, {"id": 2, "v": "b"}])
    assert (r.inserted, r.updated, r.unchanged) == (2, 0, 0)
    r = store.upsert("s", [{"id": 1, "v": "a"}, {"id": 2, "v": "c"}, {"id": 3, "v": "d"}])
    assert (r.inserted, r.updated, r.unchanged) == (1, 1, 1)
    assert store.count("s") == 3
    assert store.count() == 3


def test_cursor_roundtrip(store):
    assert store.get_cursor("x") is None
    store.set_cursor("x", "2026")
    store.set_cursor("x", "2027")
    assert store.get_cursor("x") == "2027"


def test_pipeline_is_idempotent(server, client, store):
    for name in ("autogempa", "gempaterkini", "gempadirasakan"):
        server.json(f"/DataMKG/TEWS/{name}.json", load(f"{name}.json"))
    source = get_source("bmkg-quakes")
    first = run_source(source, store, client)
    second = run_source(source, store, client)
    assert first.status == "ok" and first.result.inserted == 3
    assert second.result.inserted == 0 and second.result.unchanged == 3
    assert store.get_cursor("bmkg-quakes") == "2026-12-12T03:21:33+00:00"
    runs = store.recent_runs()
    assert [r["status"] for r in runs] == ["ok", "ok"]
    assert client.rate_limiter.interval_for("data.bmkg.go.id") == 1.0


def test_pipeline_records_errors(server, client, store):
    server.route("/DataMKG/TEWS/autogempa.json", lambda r: httpx.Response(403))
    summary = run_source(get_source("bmkg-quakes", feeds=["latest"]), store, client)
    assert summary.status == "error"
    assert store.recent_runs()[0]["status"] == "error"
    assert "error" in summary.line()


def test_interrupted_run_is_not_left_running(server, client, store):
    def interrupt(request: httpx.Request) -> httpx.Response:
        raise KeyboardInterrupt

    server.route("/DataMKG/TEWS/autogempa.json", interrupt)
    with pytest.raises(KeyboardInterrupt):
        run_source(get_source("bmkg-quakes", feeds=["latest"]), store, client)
    run = store.recent_runs()[0]
    assert (run["status"], run["error"]) == ("error", "interrupted")
    assert run["finished_at"] is not None
    assert client.validator_cache is None  # the client is handed back unchanged


def test_ckan_cursor_is_per_portal(server, client, store):
    pkg = {
        "id": "p1",
        "name": "n",
        "metadata_modified": "2026-12-01T00:00:00",
        "resources": [],
    }
    server.json(
        "/api/3/action/package_search",
        {"success": True, "result": {"count": 1, "results": [pkg]}},
    )
    run_source(get_source("ckan", portal="aceh"), store, client)
    assert store.get_cursor("ckan:aceh") == "2026-12-01T00:00:00+00:00"
    assert store.get_cursor("ckan:kaltim") is None


def test_exports():
    rows = [{"tags": ["x", "y"], "id": "a"}, {"id": "b", "extra": 1, "occurred_at": "t"}]
    text = to_csv_string(rows)
    assert text.splitlines()[0] == "id,occurred_at,tags,extra"
    assert '"[""x"", ""y""]"' in text
    buf = io.StringIO()
    assert write_jsonl(rows, buf) == 2
    assert json.loads(buf.getvalue().splitlines()[1]) == {"extra": 1, "id": "b", "occurred_at": "t"}


def test_failed_run_does_not_keep_etags_for_unsaved_data(server, store):
    """A 304 must only be trusted for responses whose records were actually stored."""
    feed_down = {"value": True}

    def latest(request: httpx.Request) -> httpx.Response:
        if request.headers.get("If-None-Match") == '"q1"':
            return httpx.Response(304)
        return httpx.Response(200, text=load("autogempa.json"), headers={"ETag": '"q1"'})

    def recent(request: httpx.Request) -> httpx.Response:
        if feed_down["value"]:
            return httpx.Response(404)
        return httpx.Response(200, text=load("gempaterkini.json"))

    server.route("/DataMKG/TEWS/autogempa.json", latest)
    server.route("/DataMKG/TEWS/gempaterkini.json", recent)
    client = PoliteClient(
        rate_limiter=HostRateLimiter(0, sleep=lambda s: None),
        validator_cache=store,
        transport=httpx.MockTransport(server.handle),
        sleep=lambda s: None,
    )
    source = get_source("bmkg-quakes", feeds=["latest", "recent_m5"])

    assert run_source(source, store, client).status == "error"
    assert store.count("bmkg-quakes") == 0

    feed_down["value"] = False
    summary = run_source(source, store, client)
    assert summary.status == "ok"
    assert store.count("bmkg-quakes") == 3  # the latest quake was not lost to a 304

    # once stored, the ETag is kept and the next run is a cheap 304
    again = run_source(source, store, client)
    assert again.not_modified == 1
    assert store.count("bmkg-quakes") == 3
    client.close()


def _serve_quakes(server):
    for name in ("autogempa", "gempaterkini", "gempadirasakan"):
        server.json(f"/DataMKG/TEWS/{name}.json", load(f"{name}.json"))


def test_quake_details_survive_when_an_event_leaves_a_feed(server, client, store):
    _serve_quakes(server)
    run_source(get_source("bmkg-quakes"), store, client)
    # Later the Papua quake is only in the M5+ feed: it has aged out of the felt feed.
    summary = run_source(get_source("bmkg-quakes", feeds=["recent_m5"]), store, client)
    assert summary.result.updated == 0
    assert summary.result.unchanged == 2
    papua = next(r for r in store.iter_records("bmkg-quakes") if r["longitude"] == 138.44)
    assert papua["felt"] == [{"mmi": "III", "places": "Sarmi, Jayapura"}]
    latest = next(store.iter_records("bmkg-quakes", limit=1))
    assert latest["shakemap_url"].endswith(".mmi.jpg")


def test_upsert_merge_fills_gaps_but_takes_new_values(store):
    store.upsert("s", [{"id": 1, "a": "x", "b": [1], "c": True}])
    result = store.upsert("s", [{"id": 1, "a": "", "b": [], "c": False}], merge=True)
    assert result.updated == 1
    assert next(store.iter_records("s")) == {"id": 1, "a": "x", "b": [1], "c": False}
    result = store.upsert("s", [{"id": 1, "a": None}], merge=True)
    assert result.unchanged == 1


def test_empty_csv_export_writes_nothing():
    assert to_csv_string([]) == ""


def test_geojson_export():
    rows = [
        {"id": "a", "latitude": -8.52, "longitude": 115.08, "magnitude": 4.8},
        {"id": "b", "latitude": None, "longitude": None},
        {"id": "c", "title": "a dataset"},
    ]
    collection = to_geojson(rows)
    assert collection["type"] == "FeatureCollection"
    [feature] = collection["features"]
    assert feature["id"] == "a"
    assert feature["geometry"] == {"type": "Point", "coordinates": [115.08, -8.52]}
    assert feature["properties"] == {"id": "a", "magnitude": 4.8}
    buf = io.StringIO()
    assert write_geojson(rows, buf) == 1
    assert json.loads(buf.getvalue()) == collection
