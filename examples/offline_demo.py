"""Run the full pipeline against the bundled synthetic fixtures, with no network.

    python examples/offline_demo.py

Useful to see what the store and exports look like before pointing nusadata at real
servers.
"""

from __future__ import annotations

import sys
import tempfile
from pathlib import Path

import httpx

from nusadata.export import to_csv_string
from nusadata.http import PoliteClient
from nusadata.pipeline import run_source
from nusadata.ratelimit import HostRateLimiter
from nusadata.sources import get_source
from nusadata.store import Store

FIXTURES = Path(__file__).resolve().parent.parent / "tests" / "fixtures"
ROUTES = {
    "/DataMKG/TEWS/autogempa.json": "autogempa.json",
    "/DataMKG/TEWS/gempaterkini.json": "gempaterkini.json",
    "/DataMKG/TEWS/gempadirasakan.json": "gempadirasakan.json",
    "/publik/prakiraan-cuaca": "prakiraan_cuaca.json",
}


def handler(request: httpx.Request) -> httpx.Response:
    if request.url.path == "/robots.txt":
        return httpx.Response(200, text="User-agent: *\nAllow: /\n")
    name = ROUTES.get(request.url.path)
    if name is None:
        return httpx.Response(404)
    return httpx.Response(200, text=(FIXTURES / name).read_text(encoding="utf-8"))


def main() -> int:
    with tempfile.TemporaryDirectory() as tmp:
        with Store(Path(tmp) / "demo.db") as store, PoliteClient(
            rate_limiter=HostRateLimiter(0),
            validator_cache=store,
            transport=httpx.MockTransport(handler),
        ) as client:
            for source in (
                get_source("bmkg-quakes"),
                get_source("bmkg-weather", adm4=["31.71.03.1001"]),
            ):
                print(run_source(source, store, client).line())
            print("\nSecond run (nothing new):")
            print(run_source(get_source("bmkg-quakes"), store, client).line())

            print("\nQuakes as CSV:")
            rows = store.iter_records("bmkg-quakes")
            columns = ["occurred_at", "magnitude", "depth_km", "latitude", "longitude", "region"]
            sys.stdout.write(to_csv_string({k: r[k] for k in columns} for r in rows))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
