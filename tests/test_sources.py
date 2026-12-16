from __future__ import annotations

import httpx
import pytest
from conftest import load

from nusadata.sources import get_source
from nusadata.sources.bmkg_quakes import parse_felt, parse_tsunami


def serve_bmkg(server):
    server.json("/DataMKG/TEWS/autogempa.json", load("autogempa.json"))
    server.json("/DataMKG/TEWS/gempaterkini.json", load("gempaterkini.json"))
    server.json("/DataMKG/TEWS/gempadirasakan.json", load("gempadirasakan.json"))


def test_quakes_merge_feeds_and_normalize(server, client):
    serve_bmkg(server)
    result = get_source("bmkg-quakes").collect(client)
    assert result.pages == 3
    ids = [r["id"] for r in result.records]
    assert len(ids) == len(set(ids)) == 3  # duplicates across feeds merged, junk row dropped
    latest = result.records[0]
    assert latest["occurred_at"] == "2026-12-12T03:21:33+00:00"
    assert latest["latitude"] == -8.52 and latest["longitude"] == 115.08
    assert latest["depth_km"] == 12 and latest["magnitude"] == 4.8
    assert latest["tsunami_potential"] is False
    assert latest["felt"][0] == {"mmi": "III-IV", "places": "Tabanan"}
    assert latest["shakemap_url"].endswith("/20261212102133.mmi.jpg")
    papua = next(r for r in result.records if r["longitude"] == 138.44)
    assert papua["felt"] == [{"mmi": "III", "places": "Sarmi, Jayapura"}]
    sulawesi = next(r for r in result.records if r["longitude"] == 121.90)
    assert sulawesi["magnitude"] == 5.1  # decimal comma handled
    assert result.cursor == latest["occurred_at"]


def test_quakes_single_feed(server, client):
    serve_bmkg(server)
    result = get_source("bmkg-quakes", feeds=["recent_m5"]).collect(client)
    assert len(result.records) == 2
    assert server.hits("/DataMKG/TEWS/autogempa.json") == 0


def test_quakes_unknown_feed(server, client):
    with pytest.raises(ValueError):
        get_source("bmkg-quakes", feeds=["nope"]).collect(client)


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Gempa tidak berpotensi tsunami", False),
        ("Berpotensi tsunami", True),
        ("", None),
        ("Dirasakan (Skala MMI)", None),
    ],
)
def test_tsunami_text(text, expected):
    assert parse_tsunami(text) is expected


def test_felt_parsing_edge_cases():
    assert parse_felt("-") == []
    assert parse_felt("II - III Bandung") == [{"mmi": "II-III", "places": "Bandung"}]
    assert parse_felt("Bandung") == [{"mmi": "", "places": "Bandung"}]


def test_weather_flattens_slots(server, client):
    server.json("/publik/prakiraan-cuaca", load("prakiraan_cuaca.json"))
    result = get_source("bmkg-weather", adm4=["31.71.03.1001"]).collect(client)
    assert len(result.records) == 3
    first = result.records[0]
    assert first["id"] == "31.71.03.1001@2026-12-12T06:00:00+00:00"
    assert first["regency"] == "Kota Adm. Jakarta Pusat"
    assert first["temperature_c"] == 32 and first["weather_en"] == "Mostly Cloudy"
    assert server.requests[-1].url.params["adm4"] == "31.71.03.1001"


def test_weather_requires_valid_code(client):
    with pytest.raises(ValueError):
        get_source("bmkg-weather").collect(client)
    with pytest.raises(ValueError):
        get_source("bmkg-weather", adm4=["3171031001"]).collect(client)


def ckan_package(i: int, modified: str) -> dict:
    return {
        "id": f"pkg-{i}",
        "name": f"dataset-{i}",
        "title": f"Dataset {i}",
        "notes": " Jumlah penduduk ",
        "organization": {"name": "bps", "title": "BPS Provinsi"},
        "license_title": "Creative Commons Attribution",
        "metadata_created": "2025-01-01T00:00:00",
        "metadata_modified": modified,
        "tags": [{"name": "penduduk"}, {"name": "demografi"}],
        "resources": [
            {"id": f"r{i}", "name": "data", "format": "csv", "url": "https://x/r.csv"},
            {"id": f"s{i}", "name": "meta", "format": "XLSX", "url": "https://x/r.xlsx"},
        ],
    }


def ckan_handler(packages, page_log):
    def handler(request: httpx.Request) -> httpx.Response:
        start = int(request.url.params["start"])
        rows = int(request.url.params["rows"])
        page_log.append(start)
        assert request.url.params["sort"] == "metadata_modified desc"
        chunk = packages[start : start + rows]
        return httpx.Response(
            200, json={"success": True, "result": {"count": len(packages), "results": chunk}}
        )

    return handler


def test_ckan_pages_and_stops_at_cursor(server, client):
    packages = [ckan_package(i, f"2026-12-{12 - i:02d}T00:00:00") for i in range(5)]
    pages: list[int] = []
    server.route("/api/3/action/package_search", ckan_handler(packages, pages))
    source = get_source("ckan", portal="kaltim", rows=2)
    first = source.collect(client)
    assert len(first.records) == 5 and pages == [0, 2, 4]
    assert first.cursor == "2026-12-12T00:00:00"
    record = first.records[0]
    assert record["id"] == "kaltim:pkg-0"
    assert record["formats"] == ["CSV", "XLSX"]
    assert record["tags"] == ["demografi", "penduduk"]
    assert record["url"] == "https://data.kaltimprov.go.id/dataset/dataset-0"

    # a new dataset appears; the next run reads one page and stops at known data
    packages.insert(0, ckan_package(9, "2026-12-13T00:00:00"))
    pages.clear()
    second = source.collect(client, cursor=first.cursor)
    assert [r["dataset_id"] for r in second.records] == ["pkg-9"]
    assert pages == [0]
    assert second.cursor == "2026-12-13T00:00:00"


def test_ckan_cut_short_keeps_cursor(server, client):
    packages = [ckan_package(i, f"2026-12-{12 - i:02d}T00:00:00") for i in range(5)]
    server.route("/api/3/action/package_search", ckan_handler(packages, []))
    result = get_source("ckan", portal="kaltim", rows=2, max_pages=1).collect(client, cursor=None)
    assert len(result.records) == 2
    assert result.cursor is None


def test_ckan_error_payload(server, client):
    server.json("/api/3/action/package_search", {"success": False, "error": {"message": "x"}})
    with pytest.raises(RuntimeError):
        get_source("ckan", portal="aceh").collect(client)


def test_ckan_unknown_portal():
    with pytest.raises(ValueError):
        get_source("ckan", portal="atlantis")


def test_quake_fields_merge_whatever_the_feed_order(server, client):
    serve_bmkg(server)
    result = get_source("bmkg-quakes", feeds=["felt", "recent_m5"]).collect(client)
    papua = next(r for r in result.records if r["longitude"] == 138.44)
    assert papua["tsunami_potential"] is False  # from the M5+ feed, not lost to the felt feed
    assert papua["felt"] == [{"mmi": "III", "places": "Sarmi, Jayapura"}]
