"""Indonesian time zones and the date formats BMKG uses.

Indonesia has three zones and no daylight saving time:

* WIB (Waktu Indonesia Barat), UTC+7: Sumatra, Java, West and Central Kalimantan
* WITA (Waktu Indonesia Tengah), UTC+8: Bali, Nusa Tenggara, South, East and North
  Kalimantan, Sulawesi
* WIT (Waktu Indonesia Timur), UTC+9: Maluku and Papua

BMKG publishes local times with the zone written after them (``"10:21:33 WIB"``) and
dates with Indonesian month abbreviations (``"12 Des 2026"``).
"""

from __future__ import annotations

import re
from datetime import UTC, datetime, timedelta, timezone

ZONES: dict[str, timezone] = {
    "WIB": timezone(timedelta(hours=7), "WIB"),
    "WITA": timezone(timedelta(hours=8), "WITA"),
    "WIT": timezone(timedelta(hours=9), "WIT"),
}

#: IANA names BMKG uses in its forecast API, mapped to the zone abbreviation.
IANA_TO_ZONE = {
    "Asia/Jakarta": "WIB",
    "Asia/Pontianak": "WIB",
    "Asia/Makassar": "WITA",
    "Asia/Jayapura": "WIT",
}

_MONTHS = {
    "jan": 1,
    "feb": 2,
    "mar": 3,
    "apr": 4,
    "mei": 5,
    "may": 5,
    "jun": 6,
    "jul": 7,
    "agu": 8,
    "agt": 8,
    "aug": 8,
    "sep": 9,
    "okt": 10,
    "oct": 10,
    "nov": 11,
    "des": 12,
    "dec": 12,
}
_DATE = re.compile(r"^\s*(\d{1,2})[\s-]+([A-Za-z]{3})[A-Za-z]*[\s-]+(\d{2}|\d{4})\s*$")
_TIME = re.compile(r"^\s*(\d{1,2}):(\d{2})(?::(\d{2}))?\s*([A-Za-z]+)?\s*$")


def zone_for_offset(offset: timedelta | None) -> str | None:
    """``timedelta(hours=8)`` -> ``"WITA"``; ``None`` for offsets Indonesia doesn't use."""
    for name, tz in ZONES.items():
        if offset == tz.utcoffset(None):
            return name
    return None


def parse_local(date_text: str | None, time_text: str | None) -> datetime | None:
    """Parse BMKG's ``Tanggal`` and ``Jam`` fields into an aware datetime.

    ``("12 Des 2026", "10:21:33 WIB")`` -> ``2026-12-12 10:21:33+07:00``. Returns ``None``
    when either part is missing or malformed, or the zone is not WIB, WITA or WIT.
    """
    if not date_text or not time_text:
        return None
    date_match = _DATE.match(date_text)
    time_match = _TIME.match(time_text)
    if not date_match or not time_match:
        return None
    day, month_name, year_text = date_match.groups()
    month = _MONTHS.get(month_name.lower())
    zone = ZONES.get((time_match.group(4) or "").upper())
    if month is None or zone is None:
        return None
    year = int(year_text) + (2000 if len(year_text) == 2 else 0)
    try:
        return datetime(
            year,
            month,
            int(day),
            int(time_match.group(1)),
            int(time_match.group(2)),
            int(time_match.group(3) or 0),
            tzinfo=zone,
        )
    except ValueError:
        return None


def to_utc_iso(value: datetime) -> str:
    """Aware datetime -> ``"2026-12-12T03:21:33+00:00"``; naive values are taken as UTC."""
    if value.tzinfo is None:
        value = value.replace(tzinfo=UTC)
    return value.astimezone(UTC).isoformat()
