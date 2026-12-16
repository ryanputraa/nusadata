"""BMKG public 3-day weather forecast per village (adm4 code).

API: https://api.bmkg.go.id/publik/prakiraan-cuaca?adm4=<code>
BMKG documents a limit of 60 requests per minute per IP and asks to be credited.
"""

from __future__ import annotations

import re
from datetime import UTC, datetime
from typing import Any, ClassVar

from ..http import PoliteClient
from .base import CollectResult, Source

URL = "https://api.bmkg.go.id/publik/prakiraan-cuaca"
ADM4 = re.compile(r"^\d{2}\.\d{2}\.\d{2}\.\d{4}$")


def to_utc_iso(value: str | None) -> str | None:
    """BMKG gives ``utc_datetime`` as ``"2026-12-12 06:00:00"``."""
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(value.replace(" ", "T"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC).isoformat()


def _num(value: Any) -> float | None:
    if value is None or value == "":
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def normalize(location: dict[str, Any], slot: dict[str, Any]) -> dict[str, Any] | None:
    occurred = to_utc_iso(slot.get("utc_datetime"))
    adm4 = location.get("adm4")
    if occurred is None or not adm4:
        return None
    return {
        "id": f"{adm4}@{occurred}",
        "occurred_at": occurred,
        "local_datetime": slot.get("local_datetime"),
        "adm4": adm4,
        "village": location.get("desa"),
        "district": location.get("kecamatan"),
        "regency": location.get("kotkab"),
        "province": location.get("provinsi"),
        "latitude": _num(location.get("lat")),
        "longitude": _num(location.get("lon")),
        "temperature_c": _num(slot.get("t")),
        "humidity_pct": _num(slot.get("hu")),
        "cloud_cover_pct": _num(slot.get("tcc")),
        "precipitation_mm": _num(slot.get("tp")),
        "weather_code": slot.get("weather"),
        "weather": slot.get("weather_desc"),
        "weather_en": slot.get("weather_desc_en"),
        "wind_from": slot.get("wd"),
        "wind_to": slot.get("wd_to"),
        "wind_deg": _num(slot.get("wd_deg")),
        "wind_speed_kmh": _num(slot.get("ws")),
        "visibility": slot.get("vs_text"),
        "analysis_date": slot.get("analysis_date"),
    }


class BmkgWeather(Source):
    name = "bmkg-weather"
    title = "BMKG 3-day village forecast"
    homepage = "https://data.bmkg.go.id/prakiraan-cuaca/"
    attribution = "Sumber data: BMKG (Badan Meteorologi, Klimatologi, dan Geofisika)"
    # 1.1 s between requests keeps us under BMKG's 60 requests per minute.
    host_intervals: ClassVar[dict[str, float]] = {"api.bmkg.go.id": 1.1}

    def collect(self, client: PoliteClient, cursor: str | None = None) -> CollectResult:
        codes = self.options.get("adm4") or []
        if not codes:
            raise ValueError("bmkg-weather needs at least one --adm4 code, e.g. 31.71.03.1001")
        result = CollectResult()
        for code in codes:
            if not ADM4.match(code):
                raise ValueError(f"invalid adm4 code {code!r}; expected NN.NN.NN.NNNN")
            resp = client.get(URL, params={"adm4": code})
            result.pages += 1
            if resp.not_modified:
                result.skipped_not_modified += 1
                continue
            payload = resp.json()
            top_location = payload.get("lokasi") or {}
            for block in payload.get("data") or []:
                location = {**top_location, **(block.get("lokasi") or {})}
                for day in block.get("cuaca") or []:
                    for slot in day or []:
                        record = normalize(location, slot)
                        if record:
                            result.records.append(record)
        result.records.sort(key=lambda r: (r["adm4"], r["occurred_at"]))
        return result
