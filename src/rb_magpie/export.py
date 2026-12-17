"""Export stored records as CSV, JSON Lines or GeoJSON."""

from __future__ import annotations

import csv
import io
import json
from collections.abc import Iterable, Mapping
from typing import Any, TextIO

#: Columns that lead every CSV export when present; the rest follow in first-seen order.
LEADING_COLUMNS = ("id", "occurred_at")
FORMATS = ("csv", "jsonl", "geojson")


def _flatten(value: Any) -> Any:
    if isinstance(value, (list, dict)):
        return json.dumps(value, ensure_ascii=False, sort_keys=True)
    return value


def write_jsonl(records: Iterable[Mapping[str, Any]], out: TextIO) -> int:
    """One JSON object per line, UTF-8, keys sorted. Returns the number of records."""
    count = 0
    for record in records:
        out.write(json.dumps(record, ensure_ascii=False, sort_keys=True) + "\n")
        count += 1
    return count


def write_csv(records: Iterable[Mapping[str, Any]], out: TextIO) -> int:
    """Write CSV with a stable header: ``id``, ``occurred_at``, then other keys as first seen.

    Nested values (lists, dicts) are written as JSON strings so nothing is lost; ``None``
    becomes an empty cell. Nothing at all is written when there are no records.
    """
    rows = list(records)
    if not rows:
        return 0
    header = [key for key in LEADING_COLUMNS if any(key in row for row in rows)]
    for row in rows:
        for key in row:
            if key not in header:
                header.append(key)
    writer = csv.DictWriter(out, fieldnames=header, lineterminator="\n")
    writer.writeheader()
    for row in rows:
        writer.writerow({k: _flatten(row.get(k)) for k in header})
    return len(rows)


def to_geojson(records: Iterable[Mapping[str, Any]]) -> dict[str, Any]:
    """A GeoJSON FeatureCollection of the records that have ``latitude`` and ``longitude``.

    Each record becomes a Point feature (coordinates in GeoJSON's longitude, latitude
    order) with the other fields as properties and ``id`` as the feature id.
    """
    features = []
    for record in records:
        lat, lon = record.get("latitude"), record.get("longitude")
        if not isinstance(lat, (int, float)) or not isinstance(lon, (int, float)):
            continue
        properties = {k: v for k, v in record.items() if k not in {"latitude", "longitude"}}
        features.append(
            {
                "type": "Feature",
                "id": record.get("id"),
                "geometry": {"type": "Point", "coordinates": [lon, lat]},
                "properties": properties,
            }
        )
    return {"type": "FeatureCollection", "features": features}


def write_geojson(records: Iterable[Mapping[str, Any]], out: TextIO) -> int:
    """Write :func:`to_geojson` output. Returns the number of features written."""
    collection = to_geojson(records)
    json.dump(collection, out, ensure_ascii=False, indent=1)
    out.write("\n")
    return len(collection["features"])


WRITERS = {"csv": write_csv, "jsonl": write_jsonl, "geojson": write_geojson}


def to_csv_string(records: Iterable[Mapping[str, Any]]) -> str:
    buffer = io.StringIO()
    write_csv(records, buffer)
    return buffer.getvalue()
