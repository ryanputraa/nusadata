from __future__ import annotations

import httpx
import pytest
from conftest import load

from rb_magpie.http import FetchError
from rb_magpie.sources import get_source
from rb_magpie.sources.bmkg_quakes import (
    FEEDS,
    feed_items,
    normalize,
    parse_coordinates,
    parse_felt,
    parse_tsunami,
)
from rb_magpie.sources.bmkg_weather import parse_forecast, slot_times
from rb_magpie.sources.ckan import CkanError, parse_portals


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


def test_quakes_unknown_feed():
    with pytest.raises(ValueError, match="unknown BMKG feed"):
        get_source("bmkg-quakes", feeds=["nope"])


def test_options_a_source_does_not_use_are_rejected():
    with pytest.raises(ValueError, match="bmkg-quakes does not use --portal"):
        get_source("bmkg-quakes", portal="aceh")
    with pytest.raises(ValueError, match="does not use --feed"):
        get_source("ckan", feeds=["latest"])
    with pytest.raises(ValueError, match="unknown source"):
        get_source("bmkg-tides")
    # None and empty values are ignored, as the CLI passes every option it has
    assert get_source("bmkg-quakes", portal=None, adm4=[]).feeds == list(FEEDS)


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


def test_weather_requires_valid_code():
    with pytest.raises(ValueError, match="at least one"):
        get_source("bmkg-weather")
    with pytest.raises(ValueError, match="invalid adm4"):
        get_source("bmkg-weather", adm4=["3171031001"])
    assert get_source("bmkg-weather", adm4="31.71.03.1001").codes == ["31.71.03.1001"]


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
    assert first.cursor == "2026-12-12T00:00:00+00:00"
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
    assert second.cursor == "2026-12-13T00:00:00+00:00"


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


def test_quake_local_time_keeps_the_zone(server, client):
    serve_bmkg(server)
    records = {r["longitude"]: r for r in get_source("bmkg-quakes").collect(client).records}
    assert records[115.08]["local_datetime"] == "2026-12-12T10:21:33+07:00"
    assert records[115.08]["local_zone"] == "WIB"
    assert records[121.90]["local_datetime"] == "2026-12-10T04:44:02+08:00"
    assert records[121.90]["local_zone"] == "WITA"
    assert records[121.90]["occurred_at"] == "2026-12-09T20:44:02+00:00"  # previous UTC day
    assert records[138.44]["local_zone"] == "WIT"


BARE_ITEM = {
    "Tanggal": "05 Agu 2026",
    "Jam": "01:02:03 WITA",
    "Lintang": "0.55 LU",
    "Bujur": "123.10 BT",
    "Magnitude": "M 4,2",
    "Kedalaman": "7 Km",
    "Wilayah": " Laut Maluku ",
}


def test_quake_without_datetime_or_coordinates_field():
    record = normalize(BARE_ITEM)
    assert record is not None
    assert record["occurred_at"] == "2026-08-04T17:02:03+00:00"
    assert record["local_datetime"] == "2026-08-05T01:02:03+08:00"
    assert (record["latitude"], record["longitude"]) == (0.55, 123.10)
    assert record["magnitude"] == 4.2
    assert record["depth_km"] == 7
    assert record["region"] == "Laut Maluku"
    assert record["tsunami_text"] is None
    assert record["shakemap_url"] is None
    assert record["id"] == "20260804T170203_0.55_123.10"


def test_datetime_wins_over_local_fields():
    record = normalize({**BARE_ITEM, "DateTime": "2026-08-04T17:02:03Z"})
    assert record is not None
    assert record["occurred_at"] == "2026-08-04T17:02:03+00:00"
    naive = normalize({**BARE_ITEM, "DateTime": "2026-08-04 17:02:03"})  # BMKG's DateTime is UTC
    assert naive is not None
    assert naive["occurred_at"] == "2026-08-04T17:02:03+00:00"


@pytest.mark.parametrize(
    ("coords", "lintang", "bujur", "expected"),
    [
        ("-8.52,115.08", None, None, (-8.52, 115.08)),
        ("", "8.52 LS", "115.08 BT", (-8.52, 115.08)),
        (None, "2,40 LU", "96,10 BT", (2.40, 96.10)),
        (None, "10.0 LU", "170.5 BB", (10.0, -170.5)),
        ("abc,def", "1 LS", "100 BT", (-1.0, 100.0)),
        ("-95.0,115.0", None, None, (None, None)),
        ("-8.0,215.0", None, None, (None, None)),
        (None, "8.52", "115.08", (None, None)),
    ],
)
def test_coordinates(coords, lintang, bujur, expected):
    assert parse_coordinates(coords, lintang, bujur) == expected


def test_quake_rows_without_time_or_place_are_dropped():
    assert normalize({**BARE_ITEM, "Jam": "01:02:03 UTC"}) is None  # unknown zone, no DateTime
    assert normalize({**BARE_ITEM, "Lintang": "-"}) is None
    assert feed_items([]) == []
    assert feed_items({"Infogempa": {"gempa": "x"}}) == []
    assert feed_items({"Infogempa": {"gempa": [1, {"a": 1}]}}) == [{"a": 1}]


def test_negative_zero_coordinates_give_a_stable_id():
    record = normalize({**BARE_ITEM, "Lintang": None, "Coordinates": "-0.001,123.1"})
    assert record is not None
    assert record["id"].endswith("_0.00_123.10")


def test_weather_local_time_has_an_offset(server, client):
    server.json("/publik/prakiraan-cuaca", load("prakiraan_cuaca.json"))
    first = get_source("bmkg-weather", adm4=["31.71.03.1001"]).collect(client).records[0]
    assert first["local_datetime"] == "2026-12-12T13:00:00+07:00"
    assert first["local_zone"] == "WIB"
    assert first["weather_code"] == 3


def test_weather_slot_times():
    # local and UTC both given: the zone follows from the gap between them
    utc, zone = slot_times(
        {"utc_datetime": "2026-12-12 06:00:00", "local_datetime": "2026-12-12 15:00:00"}, None
    )
    assert (utc.isoformat(), zone) == ("2026-12-12T06:00:00+00:00", "WIT")
    # only a local time: converted with the location's IANA zone
    utc, zone = slot_times({"local_datetime": "2026-12-12 14:00:00"}, "Asia/Makassar")
    assert (utc.isoformat(), zone) == ("2026-12-12T06:00:00+00:00", "WITA")
    # only UTC and an unknown zone: no local time, but the slot is kept
    utc, zone = slot_times({"utc_datetime": "2026-12-12T06:00:00Z"}, "Asia/Tokyo")
    assert (utc.isoformat(), zone) == ("2026-12-12T06:00:00+00:00", None)
    assert slot_times({"local_datetime": "2026-12-12 14:00:00"}, None) == (None, None)
    # only a local time that carries its offset: the offset gives the instant and zone
    utc, zone = slot_times({"local_datetime": "2026-12-12 13:00:00+07:00"}, "Asia/Jayapura")
    assert (utc.isoformat(), zone) == ("2026-12-12T06:00:00+00:00", "WIB")
    utc, zone = slot_times(
        {"utc_datetime": "2026-12-12 06:00:00", "local_datetime": "2026-12-12T14:00:00+08:00"},
        None,
    )
    assert (utc.isoformat(), zone) == ("2026-12-12T06:00:00+00:00", "WITA")
    assert slot_times({"utc_datetime": "tomorrow"}, "Asia/Jakarta") == (None, "WIB")


def test_weather_ignores_malformed_parts():
    assert parse_forecast([]) == []
    payload = {
        "lokasi": {"adm4": "31.71.03.1001", "timezone": "Asia/Jakarta", "lat": "x"},
        "data": [
            "junk",
            {"cuaca": [["junk", {"utc_datetime": "2026-12-12 06:00:00", "t": True}], None]},
        ],
    }
    [record] = parse_forecast(payload)
    assert record["latitude"] is None
    assert record["temperature_c"] is None
    assert record["local_datetime"] == "2026-12-12T13:00:00+07:00"


def test_ckan_without_count_walks_every_page(server, client):
    """Some portals omit result.count; that must not end the walk after one page."""
    packages = [ckan_package(i, f"2026-12-{12 - i:02d}T00:00:00") for i in range(5)]
    pages: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        start, rows = int(request.url.params["start"]), int(request.url.params["rows"])
        pages.append(start)
        return httpx.Response(
            200, json={"success": True, "result": {"results": packages[start : start + rows]}}
        )

    server.route("/api/3/action/package_search", handler)
    result = get_source("ckan", portal="kaltim", rows=2).collect(client)
    assert len(result.records) == 5
    assert pages == [0, 2, 4]
    assert result.cursor == "2026-12-12T00:00:00+00:00"


def test_ckan_times_are_utc_and_cursor_compares_as_time(server, client):
    packages = [
        ckan_package(1, "2026-12-02T10:00:00.250000"),
        ckan_package(2, "2026-12-02T09:59:59.999999"),
        ckan_package(3, "2026-12-01T00:00:00"),
    ]
    server.route("/api/3/action/package_search", ckan_handler(packages, []))
    source = get_source("ckan", portal="kaltim")
    first = source.collect(client)
    assert first.records[0]["occurred_at"] == "2026-12-02T10:00:00.250000+00:00"
    assert first.records[0]["created_at"] == "2025-01-01T00:00:00+00:00"
    assert first.cursor == "2026-12-02T10:00:00.250000+00:00"
    # a cursor written by an older version (no offset) still compares correctly
    again = source.collect(client, cursor="2026-12-02T09:59:59.999999")
    assert [r["dataset_id"] for r in again.records] == ["pkg-1"]


def test_ckan_portal_that_ignores_sort_is_walked_fully(server, client):
    oldest_first = [ckan_package(i, f"2026-12-{i + 1:02d}T00:00:00") for i in range(5)]
    server.route("/api/3/action/package_search", ckan_handler(oldest_first, []))
    result = get_source("ckan", portal="kaltim", rows=2).collect(
        client, cursor="2026-12-03T00:00:00+00:00"
    )
    # the first item is already known, but the order shows the portal ignored sort=,
    # so the walk continues and finds the two newer datasets on later pages
    assert sorted(r["dataset_id"] for r in result.records) == ["pkg-3", "pkg-4"]
    assert result.cursor == "2026-12-05T00:00:00+00:00"


def test_ckan_skips_packages_without_an_id(server, client):
    broken = {"name": "no-id", "metadata_modified": "2026-12-12T00:00:00"}
    packages = [broken, ckan_package(1, "2026-12-11T00:00:00")]
    server.route("/api/3/action/package_search", ckan_handler(packages, []))
    result = get_source("ckan", portal="kaltim").collect(client)
    assert [r["dataset_id"] for r in result.records] == ["pkg-1"]


def test_ckan_error_message_from_a_409(server, client):
    server.route(
        "/api/3/action/package_search",
        lambda r: httpx.Response(
            409,
            json={"success": False, "error": {"__type": "Search Query Error", "q": ["bad"]}},
        ),
    )
    with pytest.raises(CkanError, match="Search Query Error"):
        get_source("ckan", portal="kaltim").collect(client)


def test_ckan_html_instead_of_json(server, client):
    server.route("/api/3/action/package_search", lambda r: httpx.Response(200, text="<html>"))
    with pytest.raises(FetchError, match="not valid JSON"):
        get_source("ckan", portal="kaltim").collect(client)


def test_ckan_search_and_show(server, client):
    server.json("/api/3/action/package_search", load("package_search.json"))
    source = get_source("ckan", portal="kaltim")
    total, datasets = source.search(client, "penduduk", rows=5)
    assert total == 2
    assert datasets[0]["title"] == "Jumlah Penduduk per Kecamatan"
    assert datasets[1]["organization"] is None
    params = server.requests[-1].url.params
    assert (params["q"], params["rows"]) == ("penduduk", "5")

    # A portal that ignores rows still gives back no more than were asked for.
    total, datasets = source.search(client, "penduduk", rows=1)
    assert (total, len(datasets)) == (2, 1)

    server.json("/api/3/action/package_show", {"success": True, "result": ckan_package(7, "x")})
    shown = source.show(client, "dataset-7")
    assert shown["dataset_id"] == "pkg-7"
    assert shown["modified_at"] == "x"  # unparseable times are passed through
    assert shown["occurred_at"] is None
    assert server.requests[-1].url.params["id"] == "dataset-7"

    server.route(
        "/api/3/action/package_show",
        lambda r: httpx.Response(
            404, json={"success": False, "error": {"message": "Not found", "__type": "Not Found"}}
        ),
    )
    with pytest.raises(CkanError, match="Not found"):
        source.show(client, "nope")


def test_parse_portals():
    spec = "Jabar=https://opendata.jabarprov.go.id/, bad=http://x, =https://y, z=https://, ok-2=https://a.b"
    assert parse_portals(spec) == {
        "jabar": "https://opendata.jabarprov.go.id",
        "ok-2": "https://a.b",
    }
    assert parse_portals("") == {}


def test_ckan_rejects_bad_settings():
    with pytest.raises(ValueError, match="must start with"):
        get_source("ckan", base_url="data.example.go.id")
    with pytest.raises(ValueError, match="at least 1"):
        get_source("ckan", portal="kaltim", rows=-5)


def test_ckan_base_url_without_portal_is_named_after_its_host(server, client):
    """A custom portal must not borrow the kaltim preset's record ids and cursor."""
    from rb_magpie.pipeline import _state_key

    server.route("/api/3/action/package_search", ckan_handler([ckan_package(1, "x")], []))
    source = get_source("ckan", base_url="https://opendata.jabarprov.go.id/")
    assert source.portal == "opendata.jabarprov.go.id"
    assert _state_key(source) != _state_key(get_source("ckan", portal="kaltim"))
    record = source.collect(client).records[0]
    assert (record["id"], record["portal"]) == ("opendata.jabarprov.go.id:pkg-1", source.portal)
    # a preset's own URL keeps the preset's name, so its records and cursor are shared
    assert get_source("ckan", base_url="https://data.acehprov.go.id").portal == "aceh"
    assert get_source("ckan", portal="mine", base_url="https://x.example").portal == "mine"
