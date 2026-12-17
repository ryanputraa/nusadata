"""BMKG public 3-day weather forecast per village (adm4 code).

API: https://api.bmkg.go.id/publik/prakiraan-cuaca?adm4=<code>
BMKG documents a limit of 60 requests per minute per IP and asks to be credited.

Each 3-hour slot has ``utc_datetime`` and ``local_datetime`` (both without an offset)
and the location has an IANA ``timezone``. Records carry ``occurred_at`` in UTC and
``local_datetime`` with its offset, e.g. ``2026-12-12T13:00:00+07:00``.
"""

from __future__ import annotations

import re
from datetime import UTC, datetime
from typing import Any, ClassVar

from .._typing import TypedDict
from ..http import HttpClient
from ..timezones import IANA_TO_ZONE, ZONES, to_utc_iso, zone_for_offset
from .base import CollectResult, Source

URL = "https://api.bmkg.go.id/publik/prakiraan-cuaca"
ADM4 = re.compile(r"^\d{2}\.\d{2}\.\d{2}\.\d{4}$")


class WeatherRecord(TypedDict):
    id: str
    occurred_at: str
    local_datetime: str | None
    local_zone: str | None
    adm4: str
    village: str | None
    district: str | None
    regency: str | None
    province: str | None
    latitude: float | None
    longitude: float | None
    temperature_c: float | None
    humidity_pct: float | None
    cloud_cover_pct: float | None
    precipitation_mm: float | None
    weather_code: int | None
    weather: str | None
    weather_en: str | None
    wind_from: str | None
    wind_to: str | None
    wind_deg: float | None
    wind_speed_kmh: float | None
    visibility: str | None
    analysis_date: str | None


def _parse(value: Any) -> datetime | None:
    """``"2026-12-12 06:00:00"`` -> datetime, aware only if the text has an offset."""
    if not value:
        return None
    try:
        return datetime.fromisoformat(str(value).strip().replace(" ", "T"))
    except ValueError:
        return None


def _naive(value: Any) -> datetime | None:
    """``"2026-12-12 06:00:00"`` -> naive UTC datetime (BMKG sends these without an offset)."""
    parsed = _parse(value)
    return parsed.astimezone(UTC).replace(tzinfo=None) if parsed and parsed.tzinfo else parsed


def slot_times(slot: dict[str, Any], timezone_name: Any) -> tuple[datetime | None, str | None]:
    """Return ``(aware UTC time, zone abbreviation)`` for one forecast slot.

    The zone comes from the gap between the local and UTC times when both are present,
    otherwise from the location's IANA time zone. A slot with only a local time is
    converted to UTC with that zone.
    """
    utc = _naive(slot.get("utc_datetime"))
    local = _parse(slot.get("local_datetime"))
    if local is not None and local.tzinfo is not None:
        # A local time with its offset fixes the instant; keep its wall-clock reading.
        utc = utc or local.astimezone(UTC).replace(tzinfo=None)
        local = local.replace(tzinfo=None)
    zone = zone_for_offset(local - utc) if utc and local else None
    zone = zone or IANA_TO_ZONE.get(str(timezone_name or ""))
    if utc is None and local is not None and zone is not None:
        return local.replace(tzinfo=ZONES[zone]).astimezone(UTC), zone
    return (utc.replace(tzinfo=UTC) if utc else None), zone


def _num(value: Any) -> float | None:
    if value is None or value == "" or isinstance(value, bool):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _int(value: Any) -> int | None:
    number = _num(value)
    return int(number) if number is not None and number.is_integer() else None


def _text(value: Any) -> str | None:
    if value is None:
        return None
    return str(value).strip() or None


def _dict(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def normalize(location: dict[str, Any], slot: dict[str, Any]) -> WeatherRecord | None:
    utc, zone = slot_times(slot, location.get("timezone"))
    adm4 = _text(location.get("adm4"))
    if utc is None or not adm4:
        return None
    occurred = to_utc_iso(utc)
    return {
        "id": f"{adm4}@{occurred}",
        "occurred_at": occurred,
        "local_datetime": utc.astimezone(ZONES[zone]).isoformat() if zone else None,
        "local_zone": zone,
        "adm4": adm4,
        "village": _text(location.get("desa")),
        "district": _text(location.get("kecamatan")),
        "regency": _text(location.get("kotkab")),
        "province": _text(location.get("provinsi")),
        "latitude": _num(location.get("lat")),
        "longitude": _num(location.get("lon")),
        "temperature_c": _num(slot.get("t")),
        "humidity_pct": _num(slot.get("hu")),
        "cloud_cover_pct": _num(slot.get("tcc")),
        "precipitation_mm": _num(slot.get("tp")),
        "weather_code": _int(slot.get("weather")),
        "weather": _text(slot.get("weather_desc")),
        "weather_en": _text(slot.get("weather_desc_en")),
        "wind_from": _text(slot.get("wd")),
        "wind_to": _text(slot.get("wd_to")),
        "wind_deg": _num(slot.get("wd_deg")),
        "wind_speed_kmh": _num(slot.get("ws")),
        "visibility": _text(slot.get("vs_text")),
        "analysis_date": _text(slot.get("analysis_date")),
    }


def parse_forecast(payload: Any) -> list[WeatherRecord]:
    """Flatten a ``prakiraan-cuaca`` response into one record per 3-hour slot."""
    if not isinstance(payload, dict):
        return []
    top = _dict(payload.get("lokasi"))
    records: list[WeatherRecord] = []
    for block in payload.get("data") or []:
        if not isinstance(block, dict):
            continue
        location = {**top, **_dict(block.get("lokasi"))}
        for day in block.get("cuaca") or []:
            for slot in day if isinstance(day, list) else []:
                record = normalize(location, slot) if isinstance(slot, dict) else None
                if record:
                    records.append(record)
    records.sort(key=lambda r: (r["adm4"], r["occurred_at"]))
    return records


class BmkgWeather(Source):
    name = "bmkg-weather"
    title = "BMKG 3-day village forecast"
    homepage = "https://data.bmkg.go.id/prakiraan-cuaca/"
    attribution = "Sumber data: BMKG (Badan Meteorologi, Klimatologi, dan Geofisika)"
    # 1.1 s between requests keeps us under BMKG's 60 requests per minute.
    host_intervals: ClassVar[dict[str, float]] = {"api.bmkg.go.id": 1.1}

    accepts = frozenset({"adm4"})

    def __init__(self, **options: Any) -> None:
        super().__init__(**options)
        codes = options.get("adm4") or []
        self.codes: list[str] = [codes] if isinstance(codes, str) else [str(c) for c in codes]
        if not self.codes:
            raise ValueError("bmkg-weather needs at least one --adm4 code, e.g. 31.71.03.1001")
        for code in self.codes:
            if not ADM4.match(code):
                raise ValueError(f"invalid adm4 code {code!r}; expected NN.NN.NN.NNNN")

    def collect(self, client: HttpClient, cursor: str | None = None) -> CollectResult:
        result = CollectResult()
        for code in self.codes:
            resp = client.get(URL, params={"adm4": code})
            result.pages += 1
            if resp.not_modified:
                result.skipped_not_modified += 1
                continue
            result.records.extend(parse_forecast(resp.json()))
        return result
