from __future__ import annotations

import sqlite3

import pytest

from nusadata.store import SCHEMA_V1, SCHEMA_VERSION, Store, StoreError, UpsertResult, time_bound


def test_new_database_is_at_the_current_schema(tmp_path):
    with Store(tmp_path / "new.db") as store:
        assert store.schema_version == SCHEMA_VERSION
        run = store.start_run("s")
        store.finish_run(run, UpsertResult(inserted=1), requests=3, not_modified=1)
        row = store.recent_runs()[0]
        assert (row["requests"], row["not_modified"], row["inserted"]) == (3, 1, 1)


def test_database_from_before_versioning_is_migrated(tmp_path):
    path = tmp_path / "old.db"
    conn = sqlite3.connect(path)
    conn.executescript(SCHEMA_V1)
    conn.execute(
        "INSERT INTO records VALUES ('s', '1', '2026-01-01', 'x', 'x', 'h', '{\"id\": \"1\"}')"
    )
    conn.execute("INSERT INTO runs (source, started_at, status) VALUES ('s', 'x', 'ok')")
    conn.commit()
    conn.close()

    with Store(path) as store:
        assert store.schema_version == SCHEMA_VERSION
        assert store.count("s") == 1
        assert store.recent_runs()[0]["requests"] == 0
    with Store(path) as store:  # opening again is a no-op
        assert store.schema_version == SCHEMA_VERSION


def test_newer_schema_is_refused(tmp_path):
    path = tmp_path / "future.db"
    Store(path).close()
    conn = sqlite3.connect(path)
    conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION + 1}")
    conn.close()
    with pytest.raises(StoreError, match="upgrade nusadata"):
        Store(path)
    with pytest.raises(StoreError, match="upgrade nusadata"):
        Store(path, readonly=True)


def test_not_a_database(tmp_path):
    path = tmp_path / "notes.txt"
    path.write_text("this is not sqlite, just some text that is long enough " * 20)
    opened: list[sqlite3.Connection] = []
    connect = sqlite3.connect

    def spy(*args, **kwargs):
        opened.append(connect(*args, **kwargs))
        return opened[-1]

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(sqlite3, "connect", spy)
        with pytest.raises(StoreError, match="not a usable SQLite database"):
            Store(path)
    # The connection is closed, not left for the garbage collector.
    with pytest.raises(sqlite3.ProgrammingError, match="closed"):
        opened[0].execute("SELECT 1")


def test_readonly(tmp_path):
    with pytest.raises(StoreError, match="no nusadata database"):
        Store(tmp_path / "missing.db", readonly=True)
    assert not (tmp_path / "missing.db").exists()

    path = tmp_path / "data.db"
    with Store(path) as store:
        store.upsert("s", [{"id": "a", "occurred_at": "2026-01-01T00:00:00+00:00"}])
    with Store(path, readonly=True) as store:
        assert [r["id"] for r in store.iter_records("s")] == ["a"]
        with pytest.raises(sqlite3.OperationalError):
            store.upsert("s", [{"id": "b"}])

    empty = tmp_path / "empty.db"
    sqlite3.connect(empty).close()
    empty.write_bytes(b"")  # a zero-byte file is a valid, empty SQLite database
    with pytest.raises(StoreError, match="not a nusadata database"):
        Store(empty, readonly=True)


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("2026-01-01", "2026-01-01T00:00:00+00:00"),
        ("2026-01-01T07:00:00+07:00", "2026-01-01T00:00:00+00:00"),
        ("2026-01-01T00:00:00Z", "2026-01-01T00:00:00+00:00"),
        (" 2026-01-01 09:30 ", "2026-01-01T09:30:00+00:00"),
    ],
)
def test_time_bound(value, expected):
    assert time_bound(value) == expected


def test_time_bound_rejects_nonsense():
    with pytest.raises(ValueError, match="invalid time"):
        time_bound("last tuesday")


def test_since_and_until_compare_times_not_strings(store):
    store.upsert(
        "q",
        [
            {"id": "a", "occurred_at": "2026-12-12T03:21:33+00:00"},
            {"id": "b", "occurred_at": "2026-12-11T13:05:10+00:00"},
            {"id": "c", "occurred_at": None},
        ],
    )

    def ids(**kw):
        return [r["id"] for r in store.iter_records("q", **kw)]

    # 10:21:33 WIB is exactly record a; a plain string compare against "...Z" or "+07:00"
    # would have dropped it
    assert ids(since="2026-12-12T10:21:33+07:00") == ["a"]
    assert ids(since="2026-12-12T03:21:33Z") == ["a"]
    assert ids(until="2026-12-12T03:21:33Z") == ["b"]
    assert ids(since="2026-12-11", until="2026-12-12") == ["b"]
    assert ids() == ["a", "b", "c"]
    assert ids(limit=0) == []
