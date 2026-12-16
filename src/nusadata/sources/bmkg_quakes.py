"""BMKG earthquake feeds (latest, M5+ recent, and felt earthquakes).

Data: https://data.bmkg.go.id/gempabumi. BMKG asks that it is credited as the source
in any application that shows the data.
"""

from __future__ import annotations

import re
from datetime import UTC, datetime
from typing import Any, ClassVar

from ..http import PoliteClient
from ..store import merge_record
from .base import CollectResult, Source

BASE = "https://data.bmkg.go.id/DataMKG/TEWS"
SHAKEMAP_BASE = "https://static.bmkg.go.id"
FEEDS = {
    "latest": "autogempa.json",
    "recent_m5": "gempaterkini.json",
    "felt": "gempadirasakan.json",
}
_MMI = re.compile(r"^\s*([IVX]+(?:\s*-\s*[IVX]+)?)\s+(.+?)\s*$")
_DEPTH = re.compile(r"(\d+(?:[.,]\d+)?)")


def parse_coordinates(value: str | None) -> tuple[float | None, float | None]:
    if not value or "," not in value:
        return None, None
    lat, lon = value.split(",", 1)
    try:
        return float(lat), float(lon)
    except ValueError:
        return None, None


def parse_depth_km(value: str | None) -> float | None:
    if not value:
        return None
    match = _DEPTH.search(value)
    return float(match.group(1).replace(",", ".")) if match else None


def parse_tsunami(value: str | None) -> bool | None:
    if not value:
        return None
    text = value.lower()
    if "tidak berpotensi" in text or "not potential" in text:
        return False
    if "berpotensi tsunami" in text:
        return True
    return None


def parse_felt(value: str | None) -> list[dict[str, str]]:
    """Split BMKG's felt-report string, e.g. ``"III-IV Malang, II Blitar"``.

    Returns ``[{"mmi": "III-IV", "places": "Malang"}, {"mmi": "II", "places": "Blitar"}]``.
    Segments without an MMI prefix are attached to the previous intensity.
    """
    if not value or value.strip() in {"-", ""}:
        return []
    out: list[dict[str, str]] = []
    for segment in value.split(","):
        segment = segment.strip()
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


def parse_event_time(item: dict[str, Any]) -> str | None:
    raw = item.get("DateTime")
    if not raw:
        return None
    try:
        dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC).isoformat()


def normalize(item: dict[str, Any]) -> dict[str, Any] | None:
    occurred = parse_event_time(item)
    lat, lon = parse_coordinates(item.get("Coordinates"))
    if occurred is None or lat is None:
        return None
    try:
        magnitude = float(str(item.get("Magnitude", "")).replace(",", "."))
    except ValueError:
        magnitude = None
    stamp = occurred.replace("-", "").replace(":", "").replace("+0000", "Z")[:15]
    shakemap = item.get("Shakemap")
    return {
        "id": f"{stamp}_{lat:.2f}_{lon:.2f}",
        "occurred_at": occurred,
        "local_date": item.get("Tanggal"),
        "local_time": item.get("Jam"),
        "latitude": lat,
        "longitude": lon,
        "magnitude": magnitude,
        "depth_km": parse_depth_km(item.get("Kedalaman")),
        "region": (item.get("Wilayah") or "").strip(),
        "tsunami_potential": parse_tsunami(item.get("Potensi")),
        "tsunami_text": item.get("Potensi"),
        "felt": parse_felt(item.get("Dirasakan")),
        "shakemap_url": f"{SHAKEMAP_BASE}/{shakemap}" if shakemap else None,
    }


def _items(payload: dict[str, Any]) -> list[dict[str, Any]]:
    gempa = (payload.get("Infogempa") or {}).get("gempa")
    if gempa is None:
        return []
    return gempa if isinstance(gempa, list) else [gempa]


class BmkgQuakes(Source):
    name = "bmkg-quakes"
    title = "BMKG earthquakes (latest, recent M5+, felt)"
    homepage = "https://data.bmkg.go.id/gempabumi"
    attribution = "Sumber data: BMKG (Badan Meteorologi, Klimatologi, dan Geofisika)"
    host_intervals: ClassVar[dict[str, float]] = {"data.bmkg.go.id": 1.0}
    # The feeds show the same quake with different detail (only the felt feed lists where
    # it was felt, only the latest feed has a shakemap) and events age out of each feed,
    # so a blank field never erases what an earlier run stored.
    merge_updates = True

    def collect(self, client: PoliteClient, cursor: str | None = None) -> CollectResult:
        feeds = self.options.get("feeds") or list(FEEDS)
        merged: dict[str, dict[str, Any]] = {}
        result = CollectResult()
        for feed in feeds:
            if feed not in FEEDS:
                raise ValueError(f"unknown BMKG feed {feed!r}; choose from {', '.join(FEEDS)}")
            resp = client.get(f"{BASE}/{FEEDS[feed]}")
            result.pages += 1
            if resp.not_modified:
                result.skipped_not_modified += 1
                continue
            for item in _items(resp.json()):
                record = normalize(item)
                if record is None:
                    continue
                existing = merged.get(record["id"])
                if existing is not None:
                    record = merge_record(existing, record)
                merged[record["id"]] = record
        result.records = sorted(merged.values(), key=lambda r: r["occurred_at"], reverse=True)
        if result.records:
            newest = result.records[0]["occurred_at"]
            result.cursor = max(newest, cursor) if cursor else newest
        else:
            result.cursor = cursor
        return result
