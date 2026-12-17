from datetime import UTC, datetime, timedelta

import pytest

from rb_magpie.timezones import parse_local, to_utc_iso, zone_for_offset


@pytest.mark.parametrize(
    ("date", "time", "expected"),
    [
        ("12 Des 2026", "10:21:33 WIB", "2026-12-12T10:21:33+07:00"),
        ("1 Jan 2027", "00:00:00 WITA", "2027-01-01T00:00:00+08:00"),
        ("31 Mei 26", "23:59 WIT", "2026-05-31T23:59:00+09:00"),
        ("05-Agt-2026", "7:05:00 wib", "2026-08-05T07:05:00+07:00"),
        ("17 Agustus 2026", "10:00:00 WIB", "2026-08-17T10:00:00+07:00"),
        ("10 Okt 2026", "12:00:00WITA", "2026-10-10T12:00:00+08:00"),
    ],
)
def test_parse_local(date, time, expected):
    parsed = parse_local(date, time)
    assert parsed is not None
    assert parsed.isoformat() == expected


@pytest.mark.parametrize(
    ("date", "time"),
    [
        (None, "10:00:00 WIB"),
        ("12 Des 2026", None),
        ("-", "-"),
        ("30 Feb 2026", "10:00:00 WIB"),
        ("12 Xyz 2026", "10:00:00 WIB"),
        ("12 Des 2026", "10:00:00"),  # no zone: can't place it in time
        ("12 Des 2026", "10:00:00 UTC"),
        ("12 Des 2026", "25:00:00 WIB"),
    ],
)
def test_parse_local_rejects(date, time):
    assert parse_local(date, time) is None


def test_zone_for_offset_and_utc():
    assert zone_for_offset(timedelta(hours=9)) == "WIT"
    assert zone_for_offset(timedelta(hours=5, minutes=30)) is None
    assert zone_for_offset(None) is None
    assert (
        to_utc_iso(datetime(2026, 1, 1, 7, tzinfo=UTC) + timedelta(0))
        == "2026-01-01T07:00:00+00:00"
    )
    assert to_utc_iso(datetime(2026, 1, 1, 7)) == "2026-01-01T07:00:00+00:00"
    local = parse_local("1 Jan 2026", "07:00:00 WIB")
    assert local is not None
    assert to_utc_iso(local) == "2026-01-01T00:00:00+00:00"
