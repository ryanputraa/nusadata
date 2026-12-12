import argparse

import pytest

from nusadata.cli import build_parser, main, parse_duration
from nusadata.store import Store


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
    assert out_file.read_text().startswith("id,magnitude,occurred_at")


def test_bad_options_exit_2(tmp_path, capsys):
    code = main(["--db", str(tmp_path / "x.db"), "collect", "ckan", "--portal", "atlantis"])
    assert code == 2
    assert "unknown portal" in capsys.readouterr().err


def test_parser_requires_command():
    with pytest.raises(SystemExit):
        build_parser().parse_args([])
