import argparse
import json

import pytest
from conftest import load

from rb_magpie.cli import build_parser, main, parse_duration
from rb_magpie.store import Store


def test_parse_duration():
    assert parse_duration("90") == 90
    assert parse_duration("5m") == 300
    assert parse_duration("1.5h") == 5400
    with pytest.raises(argparse.ArgumentTypeError):
        parse_duration("soon")


def test_sources_lists_registry(capsys):
    assert main(["sources"]) == 0
    out = capsys.readouterr().out
    assert "bmkg-quakes" in out and "ckan" in out


def test_status_and_export(tmp_path, capsys):
    db = tmp_path / "t.db"
    with Store(db) as store:
        store.upsert("bmkg-quakes", [{"id": "1", "occurred_at": "2026-12-01", "magnitude": 5}])
    assert main(["--db", str(db), "status"]) == 0
    assert "bmkg-quakes" in capsys.readouterr().out
    out_file = tmp_path / "q.csv"
    assert main(["--db", str(db), "export", "bmkg-quakes", "-o", str(out_file)]) == 0
    assert out_file.read_text().startswith("id,occurred_at,magnitude")


def test_bad_options_exit_2(tmp_path, capsys):
    code = main(["--db", str(tmp_path / "x.db"), "collect", "ckan", "--portal", "atlantis"])
    assert code == 2
    assert "unknown portal" in capsys.readouterr().err


def test_parser_requires_command():
    with pytest.raises(SystemExit):
        build_parser().parse_args([])


def test_db_option_works_before_or_after_the_command(tmp_path, capsys):
    db = tmp_path / "after.db"
    with Store(db) as store:
        store.upsert("ckan", [{"id": "x", "occurred_at": "2026-01-01T00:00:00+00:00"}])
    assert main(["status", "--db", str(db)]) == 0
    assert "ckan" in capsys.readouterr().out
    assert main(["--db", str(db), "status", "-v"]) == 0
    assert "ckan" in capsys.readouterr().out


def test_db_from_environment(tmp_path, monkeypatch, capsys):
    db = tmp_path / "env.db"
    with Store(db) as store:
        store.upsert("ckan", [{"id": "x"}])
    monkeypatch.setenv("MAGPIE_DB", str(db))
    assert main(["status"]) == 0
    assert "ckan" in capsys.readouterr().out


@pytest.mark.parametrize(
    ("argv", "message"),
    [
        (["collect", "bmkg-weather"], "at least one --adm4"),
        (["collect", "bmkg-weather", "--adm4", "3171031001"], "invalid adm4"),
        (["collect", "bmkg-quakes", "--portal", "aceh"], "does not use --portal"),
        (["watch", "ckan", "--base-url", "ftp://x"], "must start with"),
    ],
)
def test_option_errors_exit_2_without_recording_a_run(tmp_path, capsys, argv, message):
    db = tmp_path / "x.db"
    assert main(["--db", str(db), *argv]) == 2
    assert message in capsys.readouterr().err
    assert not db.exists()  # nothing was opened, fetched or recorded


@pytest.mark.parametrize(
    "argv",
    [
        ["collect", "ckan", "--rows", "0"],
        ["collect", "ckan", "--max-pages", "-1"],
        ["collect", "ckan", "--min-interval", "-1"],
        ["collect", "ckan", "--min-interval", "nan"],
        ["collect", "bmkg-quakes", "--feed", "tsunami"],
        ["watch", "bmkg-quakes", "--every", "10s"],
        ["watch", "bmkg-quakes", "--times", "x"],
        ["export", "bmkg-quakes", "--since", "yesterday"],
        ["export", "bmkg-quakes", "--limit", "0"],
        ["export", "bmkg-quakes", "--format", "xlsx"],
    ],
)
def test_argument_validation(argv, capsys):
    with pytest.raises(SystemExit) as info:
        main(argv)
    assert info.value.code == 2
    assert "error" in capsys.readouterr().err


def test_export_formats_and_filters(tmp_path, capsys):
    db = tmp_path / "q.db"
    with Store(db) as store:
        store.upsert(
            "bmkg-quakes",
            [
                {
                    "id": "a",
                    "occurred_at": "2026-12-12T03:21:33+00:00",
                    "latitude": -8.5,
                    "longitude": 115.1,
                },
                {
                    "id": "b",
                    "occurred_at": "2026-12-01T00:00:00+00:00",
                    "latitude": 1.0,
                    "longitude": 120.0,
                },
            ],
        )
    base = ["--db", str(db), "export", "bmkg-quakes"]
    assert main([*base, "--format", "jsonl", "--since", "2026-12-12T10:21:33+07:00"]) == 0
    captured = capsys.readouterr()
    assert [json.loads(line)["id"] for line in captured.out.splitlines()] == ["a"]
    assert "exported 1 record(s)" in captured.err

    assert main([*base, "--format", "geojson", "--until", "2026-12-02", "-o", "-"]) == 0
    collection = json.loads(capsys.readouterr().out)
    assert [f["id"] for f in collection["features"]] == ["b"]

    assert main([*base, "--limit", "1"]) == 0
    assert capsys.readouterr().out.splitlines()[1].startswith("a,")


def test_export_without_a_database(tmp_path, capsys):
    assert main(["--db", str(tmp_path / "none.db"), "export", "ckan"]) == 1
    assert "no Magpie database" in capsys.readouterr().err
    assert not (tmp_path / "none.db").exists()


def test_status_without_a_database(tmp_path, capsys):
    assert main(["--db", str(tmp_path / "none.db"), "status"]) == 0
    assert "no database" in capsys.readouterr().out


def test_not_a_database_is_a_clean_error(tmp_path, capsys):
    bad = tmp_path / "bad.db"
    bad.write_text("hello " * 200)
    assert main(["--db", str(bad), "status"]) == 1
    assert "not a usable SQLite database" in capsys.readouterr().err


def test_export_to_unwritable_path(tmp_path, capsys):
    db = tmp_path / "q.db"
    Store(db).close()
    assert main(["--db", str(db), "export", "ckan", "-o", str(tmp_path / "no" / "x.csv")]) == 1
    assert "error:" in capsys.readouterr().err


def test_broken_pipe_exits_quietly(tmp_path, monkeypatch):
    db = tmp_path / "q.db"
    with Store(db) as store:
        store.upsert("ckan", [{"id": "x"}])

    def broken(*args, **kwargs):
        raise BrokenPipeError

    monkeypatch.setattr("rb_magpie.cli.WRITERS", {"csv": broken})
    monkeypatch.setattr("os.dup2", lambda *a: None)
    assert main(["--db", str(db), "export", "ckan"]) == 141


def test_sources_shows_attribution(capsys):
    assert main(["sources"]) == 0
    assert "Sumber data: BMKG" in capsys.readouterr().out


def _serve(monkeypatch, server):
    """Make the CLI's clients talk to the fake server, with no real sleeping."""
    import httpx

    from rb_magpie import cli

    original = cli.PoliteClient

    def client(**kwargs):
        kwargs["transport"] = httpx.MockTransport(server.handle)
        kwargs["sleep"] = lambda s: None
        kwargs["rate_limiter"] = cli.HostRateLimiter(0, sleep=lambda s: None)
        return original(**kwargs)

    monkeypatch.setattr(cli, "PoliteClient", client)
    monkeypatch.setattr(cli.time, "sleep", lambda s: None)


def test_collect_and_watch_end_to_end(tmp_path, monkeypatch, capsys, server):
    for name in ("autogempa", "gempaterkini", "gempadirasakan"):
        server.json(f"/DataMKG/TEWS/{name}.json", load(f"{name}.json"))
    _serve(monkeypatch, server)
    db = str(tmp_path / "q.db")
    assert main(["--db", db, "collect", "bmkg-quakes"]) == 0
    out = capsys.readouterr().out
    assert "3 new" in out
    assert "Sumber data: BMKG" in out
    assert main(["--db", db, "watch", "bmkg-quakes", "--every", "1m", "--times", "2"]) == 0
    out = capsys.readouterr().out
    assert out.count("0 new, 0 changed, 3 unchanged") == 2
    assert main(["--db", db, "status"]) == 0
    assert "3 req" in capsys.readouterr().out


def test_collect_failure_exits_1(tmp_path, monkeypatch, capsys, server):
    server.robots = "User-agent: *\nDisallow: /\n"
    _serve(monkeypatch, server)
    db = str(tmp_path / "q.db")
    assert main(["--db", db, "collect", "bmkg-quakes", "--feed", "latest"]) == 1
    assert "robots.txt disallows" in capsys.readouterr().out
    assert main(["--db", db, "watch", "bmkg-quakes", "--times", "1"]) == 1


def test_terbilang_command(capsys):
    assert main(["terbilang", "1250000.50", "--rupiah"]) == 0
    assert capsys.readouterr().out == "satu juta dua ratus lima puluh ribu rupiah lima puluh sen\n"
    assert main(["terbilang", "-3.05"]) == 0
    assert capsys.readouterr().out == "minus tiga koma nol lima\n"
    assert main(["terbilang", "lots"]) == 2
    assert "not a number" in capsys.readouterr().err
    assert main(["terbilang", "1e30", "--rupiah"]) == 2
    assert "too large" in capsys.readouterr().err


def test_ppn_command(capsys):
    assert main(["ppn", "7500000"]) == 0
    out = capsys.readouterr().out
    assert "Rp 825.000" in out
    assert "delapan juta tiga ratus dua puluh lima ribu rupiah" in out
    assert main(["ppn", "107", "--mode", "ppn_full", "--includes-tax"]) == 0
    assert "closest total is Rp 106" in capsys.readouterr().out
    assert main(["ppn", "1110000", "--includes-tax", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["price"] == "1000000"
    assert main(["ppn", "1e30"]) == 2
    assert "too large" in capsys.readouterr().err


def test_npwp_command(capsys):
    assert main(["npwp", "01.234.567.8-901.000"]) == 0
    out = capsys.readouterr().out
    assert "valid format (npwp15)" in out
    assert "0012345678901000" in out
    assert main(["npwp", "1234567890123456"]) == 1
    assert "invalid format" in capsys.readouterr().out
    assert main(["npwp", "0012345678901000", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["kind"] == "npwp16"
