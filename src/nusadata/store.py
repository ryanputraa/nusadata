"""SQLite storage: normalized records, run history, crawl state and HTTP validators."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

SCHEMA = """
CREATE TABLE IF NOT EXISTS records (
    source       TEXT NOT NULL,
    record_id    TEXT NOT NULL,
    occurred_at  TEXT,
    first_seen   TEXT NOT NULL,
    last_seen    TEXT NOT NULL,
    content_hash TEXT NOT NULL,
    payload      TEXT NOT NULL,
    PRIMARY KEY (source, record_id)
);
CREATE INDEX IF NOT EXISTS idx_records_occurred ON records (source, occurred_at);

CREATE TABLE IF NOT EXISTS runs (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    source      TEXT NOT NULL,
    started_at  TEXT NOT NULL,
    finished_at TEXT,
    status      TEXT NOT NULL,
    inserted    INTEGER NOT NULL DEFAULT 0,
    updated     INTEGER NOT NULL DEFAULT 0,
    unchanged   INTEGER NOT NULL DEFAULT 0,
    error       TEXT
);

CREATE TABLE IF NOT EXISTS source_state (
    source     TEXT PRIMARY KEY,
    cursor     TEXT,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS http_validators (
    url           TEXT PRIMARY KEY,
    etag          TEXT,
    last_modified TEXT
);
"""


def utcnow() -> str:
    return datetime.now(UTC).replace(microsecond=0).isoformat()


def content_hash(payload: Mapping[str, Any]) -> str:
    blob = json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


def is_blank(value: Any) -> bool:
    """``None``, an empty string, list or dict. ``False`` and ``0`` are real values."""
    return value is None or (isinstance(value, (str, list, dict)) and not value)


def merge_record(primary: Mapping[str, Any], fallback: Mapping[str, Any]) -> dict[str, Any]:
    """``primary`` with its blank fields filled in from ``fallback``."""
    merged = dict(fallback)
    for key, value in primary.items():
        if not is_blank(value) or key not in merged:
            merged[key] = value
    return merged


@dataclass
class UpsertResult:
    inserted: int = 0
    updated: int = 0
    unchanged: int = 0

    def __iadd__(self, other: UpsertResult) -> UpsertResult:
        self.inserted += other.inserted
        self.updated += other.updated
        self.unchanged += other.unchanged
        return self


class Store:
    def __init__(self, path: str | Path = "nusadata.db") -> None:
        self.path = str(path)
        if self.path != ":memory:":
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(self.path)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.executescript(SCHEMA)

    def close(self) -> None:
        self.conn.close()

    def __enter__(self) -> Store:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    # -- records ---------------------------------------------------------------
    def upsert(
        self, source: str, records: Iterable[Mapping[str, Any]], merge: bool = False
    ) -> UpsertResult:
        """Insert new records, update changed ones, and count unchanged ones.

        Each record must have an ``id`` key; ``occurred_at`` is optional and indexed.
        With ``merge=True`` a blank field in an incoming record (``None``, ``""``, ``[]``)
        keeps the stored value instead of erasing it. Sources whose feeds show the same
        item with more or less detail over time use this.
        """
        result = UpsertResult()
        now = utcnow()
        with self.conn:
            for record in records:
                record_id = str(record["id"])
                row = self.conn.execute(
                    "SELECT content_hash, payload FROM records WHERE source=? AND record_id=?",
                    (source, record_id),
                ).fetchone()
                if merge and row is not None:
                    record = merge_record(record, json.loads(row["payload"]))
                digest = content_hash(record)
                payload = json.dumps(record, ensure_ascii=False, sort_keys=True)
                if row is None:
                    self.conn.execute(
                        "INSERT INTO records VALUES (?,?,?,?,?,?,?)",
                        (source, record_id, record.get("occurred_at"), now, now, digest, payload),
                    )
                    result.inserted += 1
                elif row["content_hash"] != digest:
                    self.conn.execute(
                        "UPDATE records SET occurred_at=?, last_seen=?, content_hash=?, payload=? "
                        "WHERE source=? AND record_id=?",
                        (record.get("occurred_at"), now, digest, payload, source, record_id),
                    )
                    result.updated += 1
                else:
                    self.conn.execute(
                        "UPDATE records SET last_seen=? WHERE source=? AND record_id=?",
                        (now, source, record_id),
                    )
                    result.unchanged += 1
        return result

    def iter_records(
        self, source: str, since: str | None = None, limit: int | None = None
    ) -> Iterator[dict[str, Any]]:
        sql = "SELECT payload FROM records WHERE source=?"
        args: list[Any] = [source]
        if since:
            sql += " AND occurred_at >= ?"
            args.append(since)
        sql += " ORDER BY occurred_at DESC, record_id"
        if limit:
            sql += " LIMIT ?"
            args.append(limit)
        for row in self.conn.execute(sql, args):
            yield json.loads(row["payload"])

    def count(self, source: str | None = None) -> int:
        if source:
            row = self.conn.execute("SELECT COUNT(*) FROM records WHERE source=?", (source,))
        else:
            row = self.conn.execute("SELECT COUNT(*) FROM records")
        return int(row.fetchone()[0])

    def sources(self) -> list[tuple[str, int, str | None]]:
        rows = self.conn.execute(
            "SELECT source, COUNT(*), MAX(last_seen) FROM records GROUP BY source ORDER BY source"
        )
        return [(r[0], r[1], r[2]) for r in rows]

    # -- crawl state -------------------------------------------------------------
    def get_cursor(self, source: str) -> str | None:
        row = self.conn.execute("SELECT cursor FROM source_state WHERE source=?", (source,))
        found = row.fetchone()
        return found["cursor"] if found else None

    def set_cursor(self, source: str, cursor: str | None) -> None:
        with self.conn:
            self.conn.execute(
                "INSERT INTO source_state VALUES (?,?,?) "
                "ON CONFLICT(source) DO UPDATE SET cursor=excluded.cursor, "
                "updated_at=excluded.updated_at",
                (source, cursor, utcnow()),
            )

    # -- runs ----------------------------------------------------------------------
    def start_run(self, source: str) -> int:
        with self.conn:
            cur = self.conn.execute(
                "INSERT INTO runs (source, started_at, status) VALUES (?,?,'running')",
                (source, utcnow()),
            )
        assert cur.lastrowid is not None
        return cur.lastrowid

    def finish_run(
        self, run_id: int, result: UpsertResult, status: str = "ok", error: str | None = None
    ) -> None:
        with self.conn:
            self.conn.execute(
                "UPDATE runs SET finished_at=?, status=?, inserted=?, updated=?, unchanged=?, "
                "error=? WHERE id=?",
                (
                    utcnow(),
                    status,
                    result.inserted,
                    result.updated,
                    result.unchanged,
                    error,
                    run_id,
                ),
            )

    def recent_runs(self, limit: int = 20) -> list[sqlite3.Row]:
        return list(self.conn.execute("SELECT * FROM runs ORDER BY id DESC LIMIT ?", (limit,)))

    # -- ValidatorCache protocol ---------------------------------------------------
    def get_validators(self, url: str) -> tuple[str | None, str | None]:
        row = self.conn.execute(
            "SELECT etag, last_modified FROM http_validators WHERE url=?", (url,)
        ).fetchone()
        return (row["etag"], row["last_modified"]) if row else (None, None)

    def set_validators(self, url: str, etag: str | None, last_modified: str | None) -> None:
        if not etag and not last_modified:
            # The server stopped sending validators; don't keep sending stale ones.
            with self.conn:
                self.conn.execute("DELETE FROM http_validators WHERE url=?", (url,))
            return
        with self.conn:
            self.conn.execute(
                "INSERT INTO http_validators VALUES (?,?,?) ON CONFLICT(url) DO UPDATE SET "
                "etag=excluded.etag, last_modified=excluded.last_modified",
                (url, etag, last_modified),
            )
