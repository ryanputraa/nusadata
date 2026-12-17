"""Run the full pipeline against the bundled synthetic fixtures, with no network.

    python examples/offline_demo.py                 # temporary database, thrown away
    python examples/offline_demo.py --db demo.db    # keep it, then try:
    magpie --db demo.db status
    magpie --db demo.db export bmkg-quakes --format geojson

Every request goes to an in-process fake server that answers with the files in
``tests/fixtures``. Those are synthetic samples in the shape of the real APIs, so the
quakes, forecasts and datasets you see are made up.
"""

from __future__ import annotations

import argparse
import sys
import tempfile
from pathlib import Path

import httpx

from rb_magpie.export import to_csv_string
from rb_magpie.http import PoliteClient
from rb_magpie.pipeline import run_source
from rb_magpie.ratelimit import HostRateLimiter
from rb_magpie.sources import get_source
from rb_magpie.store import Store

FIXTURES = Path(__file__).resolve().parent.parent / "tests" / "fixtures"
ROUTES = {
    "/DataMKG/TEWS/autogempa.json": "autogempa.json",
    "/DataMKG/TEWS/gempaterkini.json": "gempaterkini.json",
    "/DataMKG/TEWS/gempadirasakan.json": "gempadirasakan.json",
    "/publik/prakiraan-cuaca": "prakiraan_cuaca.json",
    "/api/3/action/package_search": "package_search.json",
}


def handler(request: httpx.Request) -> httpx.Response:
    if request.url.path == "/robots.txt":
        return httpx.Response(200, text="User-agent: *\nAllow: /\n")
    name = ROUTES.get(request.url.path)
    if name is None:
        return httpx.Response(404)
    return httpx.Response(200, text=(FIXTURES / name).read_text(encoding="utf-8"))


def run(db: Path) -> None:
    with (
        Store(db) as store,
        PoliteClient(
            rate_limiter=HostRateLimiter(0),
            validator_cache=store,
            transport=httpx.MockTransport(handler),
        ) as client,
    ):
        for source in (
            get_source("bmkg-quakes"),
            get_source("bmkg-weather", adm4=["31.71.03.1001"]),
            get_source("ckan", portal="kaltim"),
        ):
            print(run_source(source, store, client).line())
        print("\nSecond run (nothing new):")
        print(run_source(get_source("bmkg-quakes"), store, client).line())

        print("\nQuakes as CSV:")
        rows = store.iter_records("bmkg-quakes")
        columns = ["occurred_at", "local_datetime", "local_zone", "magnitude", "region"]
        sys.stdout.write(to_csv_string({k: r[k] for k in columns} for r in rows))
        print("\nSumber data: BMKG (Badan Meteorologi, Klimatologi, dan Geofisika)")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run Magpie against bundled synthetic fixtures.")
    parser.add_argument("--db", type=Path, help="keep the database at this path")
    args = parser.parse_args(argv)
    if args.db:
        run(args.db)
        print(f"\nDatabase kept at {args.db}")
        return 0
    with tempfile.TemporaryDirectory() as tmp:
        run(Path(tmp) / "demo.db")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
