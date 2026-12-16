"""BMKG earthquake feeds (latest, M5+ recent, and felt earthquakes).

Data: https://data.bmkg.go.id/gempabumi/. BMKG asks that it is credited as the source
in any application that shows the data.

Each feed item gives the time twice: ``DateTime`` in UTC and ``Tanggal``/``Jam`` in the
local zone of the epicentre (WIB, WITA or WIT). Records keep both: ``occurred_at`` in UTC
for sorting and filtering, ``local_datetime`` with its UTC offset for display.
"""

from __future__ import annotations

import re
from datetime import datetime
from typing import Any, ClassVar, cast

from .._typing import TypedDict
from ..http import HttpClient
from ..store import merge_record
from ..timezones import parse_local, to_utc_iso, zone_for_offset
from .base import CollectResult, Source

BASE = "https://data.bmkg.go.id/DataMKG/TEWS"
FEEDS = {
    "latest": "autogempa.json",
    "recent_m5": "gempaterkini.json",
    "felt": "gempadirasakan.json",
}
_MMI = re.compile(r"^\s*([IVX]+(?:\s*-\s*[IVX]+)?)\s+(.+?)\s*$")
_NUMBER = re.compile(r"-?\d+(?:[.,]\d+)?")
_HEMISPHERE = re.compile(r"(\d+(?:[.,]\d+)?)\s*(LS|LU|BT|BB)\b", re.IGNORECASE)


class FeltReport(TypedDict):
    """One intensity on the MMI scale and the places that reported it."""

    mmi: str
    places: str


class QuakeRecord(TypedDict):
    id: str
    occurred_at: str
    local_datetime: str | None
    local_zone: str | None
    latitude: float
    longitude: float
    magnitude: float | None
    depth_km: float | None
    region: str
    tsunami_potential: bool | None
    tsunami_text: str | None
    felt: list[FeltReport]
    shakemap_url: str | None


def feed_url(feed: str) -> str:
    return f"{BASE}/{FEEDS[feed]}"


def _number(value: Any) -> float | None:
    if value is None:
        return None
    match = _NUMBER.search(str(value))
    return float(match.group(0).replace(",", ".")) if match else None


def _hemisphere(value: Any) -> float | None:
    """``"8.52 LS"`` -> ``-8.52``; LU/LS are north/south, BT/BB east/west."""
    match = _HEMISPHERE.search(str(value or ""))
    if not match:
        return None
    number = float(match.group(1).replace(",", "."))
    return -number if match.group(2).upper() in {"LS", "BB"} else number


def parse_coordinates(
    value: str | None, lintang: str | None = None, bujur: str | None = None
) -> tuple[float | None, float | None]:
    """Read ``Coordinates`` (``"-8.52,115.08"``), or ``Lintang``/``Bujur`` if it is missing.

    Values outside -90..90 / -180..180 are rejected.
    """
    lat: float | None = None
    lon: float | None = None
    if value and "," in value:
        lat_text, lon_text = value.split(",", 1)
        try:
            lat, lon = float(lat_text), float(lon_text)
        except ValueError:
            lat = lon = None
    if lat is None or lon is None:
        lat, lon = _hemisphere(lintang), _hemisphere(bujur)
    if lat is None or lon is None or not (-90 <= lat <= 90 and -180 <= lon <= 180):
        return None, None
    return lat, lon


def parse_depth_km(value: str | None) -> float | None:
    depth = _number(value)
    return abs(depth) if depth is not None else None


def parse_tsunami(value: str | None) -> bool | None:
    if not value:
        return None
    text = value.lower()
    if "tidak berpotensi" in text or "not potential" in text:
        return False
    if "berpotensi tsunami" in text:
        return True
    return None


def parse_felt(value: str | None) -> list[FeltReport]:
    """Split BMKG's felt-report string, e.g. ``"III-IV Malang, II Blitar"``.

    Returns ``[{"mmi": "III-IV", "places": "Malang"}, {"mmi": "II", "places": "Blitar"}]``.
    Segments without an MMI prefix are attached to the previous intensity.
    """
    if not value or value.strip() in {"-", ""}:
        return []
    out: list[FeltReport] = []
    for raw in value.split(","):
        segment = raw.strip()
        if not segment:
            continue
        match = _MMI.match(segment)
        if match:
            out.append({"mmi": match.group(1).replace(" ", ""), "places": match.group(2)})
        elif out:
            out[-1]["places"] += f", {segment}"
        else:
            out.append({"mmi": "", "places": segment})
    return out


def parse_event_time(item: dict[str, Any]) -> tuple[str | None, datetime | None]:
    """Return ``(occurred_at in UTC, local datetime with offset)``.

    ``DateTime`` is authoritative for the instant; when it is missing or malformed the
    local ``Tanggal``/``Jam`` pair is converted instead, using the WIB/WITA/WIT suffix.
    """
    local = parse_local(item.get("Tanggal"), item.get("Jam"))
    raw = item.get("DateTime")
    occurred: str | None = None
    if raw:
        try:
            occurred = to_utc_iso(datetime.fromisoformat(str(raw).strip()))
        except ValueError:
            occurred = None
    if occurred is None and local is not None:
        occurred = to_utc_iso(local)
    return occurred, local


def _record_id(occurred: str, lat: float, lon: float) -> str:
    stamp = occurred[:19].replace("-", "").replace(":", "")  # 20261212T032133
    # round() + 0.0 turns -0.0 into 0.0 so the id doesn't flip between "-0.00" and "0.00"
    return f"{stamp}_{round(lat, 2) + 0.0:.2f}_{round(lon, 2) + 0.0:.2f}"


def normalize(item: dict[str, Any]) -> QuakeRecord | None:
    occurred, local = parse_event_time(item)
    lat, lon = parse_coordinates(item.get("Coordinates"), item.get("Lintang"), item.get("Bujur"))
    if occurred is None or lat is None or lon is None:
        return None
    shakemap = item.get("Shakemap")
    return {
        "id": _record_id(occurred, lat, lon),
        "occurred_at": occurred,
        "local_datetime": local.isoformat() if local else None,
        "local_zone": zone_for_offset(local.utcoffset()) if local else None,
        "latitude": lat,
        "longitude": lon,
        "magnitude": _number(item.get("Magnitude")),
        "depth_km": parse_depth_km(item.get("Kedalaman")),
        "region": (item.get("Wilayah") or "").strip(),
        "tsunami_potential": parse_tsunami(item.get("Potensi")),
        "tsunami_text": (item.get("Potensi") or "").strip() or None,
        "felt": parse_felt(item.get("Dirasakan")),
        "shakemap_url": f"{BASE}/{shakemap}" if shakemap else None,
    }


def feed_items(payload: Any) -> list[dict[str, Any]]:
    """The ``Infogempa.gempa`` items; the latest feed has one object, the others a list."""
    info = payload.get("Infogempa") if isinstance(payload, dict) else None
    gempa = info.get("gempa") if isinstance(info, dict) else None
    if isinstance(gempa, dict):
        return [gempa]
    if isinstance(gempa, list):
        return [item for item in gempa if isinstance(item, dict)]
    return []


class BmkgQuakes(Source):
    name = "bmkg-quakes"
    title = "BMKG earthquakes (latest, recent M5+, felt)"
    homepage = "https://data.bmkg.go.id/gempabumi/"
    attribution = "Sumber data: BMKG (Badan Meteorologi, Klimatologi, dan Geofisika)"
    host_intervals: ClassVar[dict[str, float]] = {"data.bmkg.go.id": 1.0}
    # The feeds show the same quake with different detail (only the felt feed lists where
    # it was felt, only the latest feed has a shakemap) and events age out of each feed,
    # so a blank field never erases what an earlier run stored.
    merge_updates = True
    accepts = frozenset({"feeds"})

    def __init__(self, **options: Any) -> None:
        super().__init__(**options)
        self.feeds: list[str] = list(options.get("feeds") or FEEDS)
        for feed in self.feeds:
            if feed not in FEEDS:
                raise ValueError(f"unknown BMKG feed {feed!r}; choose from {', '.join(FEEDS)}")

    def collect(self, client: HttpClient, cursor: str | None = None) -> CollectResult:
        merged: dict[str, QuakeRecord] = {}
        result = CollectResult()
        for feed in self.feeds:
            resp = client.get(feed_url(feed))
            result.pages += 1
            if resp.not_modified:
                result.skipped_not_modified += 1
                continue
            for item in feed_items(resp.json()):
                record = normalize(item)
                if record is None:
                    continue
                existing = merged.get(record["id"])
                if existing is not None:
                    record = cast(QuakeRecord, merge_record(existing, record))
                merged[record["id"]] = record
        records = sorted(merged.values(), key=lambda r: r["occurred_at"], reverse=True)
        result.records.extend(records)
        if records:
            newest = records[0]["occurred_at"]
            result.cursor = max(newest, cursor) if cursor else newest
        else:
            result.cursor = cursor
        return result
