# nusadata

Polite, incremental collectors for Indonesian open data, with a SQLite store, CSV and
JSON Lines exports, and a small CLI.

It is built the way a production crawler should be: it reads `robots.txt` before it
touches a host, paces itself per host, backs off when a server says it is busy, uses
`ETag`/`Last-Modified` so unchanged feeds are not downloaded twice, and keeps a cursor
so each run only picks up what is new.

| Source | What you get | Publisher |
| --- | --- | --- |
| `bmkg-quakes` | Latest earthquake, the 15 most recent M5+ events and the 15 most recent felt events, merged and de-duplicated | [BMKG](https://data.bmkg.go.id/gempabumi) |
| `bmkg-weather` | 3-day forecast in 3-hour steps for any village (`adm4` code) | [BMKG](https://data.bmkg.go.id/prakiraan-cuaca/) |
| `ckan` | Dataset catalogue of any CKAN portal, with presets for Satu Data Kalimantan Timur, Satu Data Aceh and BNPB | portal owner |

## Install

```bash
pip install -e .            # Python 3.10+, one dependency (httpx)
pip install -e ".[dev]"     # plus pytest and ruff
```

## Usage

```bash
nusadata sources                                   # what can be collected
nusadata collect bmkg-quakes                       # all three earthquake feeds
nusadata collect bmkg-weather --adm4 31.71.03.1001 --adm4 32.73.08.1002
nusadata collect ckan --portal kaltim              # Satu Data Kaltim catalogue
nusadata collect ckan --base-url https://example.go.id --query "penduduk"
nusadata watch bmkg-quakes --every 5m              # keep collecting, with jitter
nusadata status                                    # record counts and run history
nusadata export bmkg-quakes --format csv -o quakes.csv
nusadata export ckan --format jsonl --since 2026-01-01
```

A run prints one line, for example:

```text
bmkg-quakes: ok | 3 new, 0 changed, 0 unchanged | 3 request(s), 0 not modified
Sumber data: BMKG (Badan Meteorologi, Klimatologi, dan Geofisika)
```

To see the whole pipeline without touching any server, run the offline demo, which
serves the bundled synthetic fixtures through a mock transport:

```bash
python examples/offline_demo.py
```

## What the records look like

Each source normalizes its data into flat records with a stable `id`, so re-running a
collection updates rows in place instead of duplicating them.

```json
{
  "id": "20261212T032133_-8.52_115.08",
  "occurred_at": "2026-12-12T03:21:33+00:00",
  "magnitude": 4.8,
  "depth_km": 12.0,
  "latitude": -8.52,
  "longitude": 115.08,
  "region": "Pusat gempa berada di darat 10 km BaratLaut Tabanan",
  "tsunami_potential": false,
  "felt": [{"mmi": "III-IV", "places": "Tabanan"}, {"mmi": "III", "places": "Denpasar"}],
  "shakemap_url": "https://static.bmkg.go.id/20261212102133.mmi.jpg"
}
```

Text that BMKG publishes as free text is parsed into fields (`"12 km"` becomes
`depth_km: 12.0`, `"5,1"` becomes `5.1`, felt reports become a list of intensity and
places, tsunami text becomes a boolean), and the original strings are kept alongside
where they carry meaning.

## How it works

```text
 Source.collect() ──► PoliteClient ──► robots.txt check ──► per-host pacing ──► GET
        │                  ▲                                     │
        │                  └──── ETag / Last-Modified ◄──────────┤  304 → skip
        ▼                                                        ▼
  normalized records ──► Store.upsert() (content hash) ──► records / runs / cursors
                                                                 │
                                             nusadata export ◄───┘  CSV, JSON Lines
```

* **`http.PoliteClient`**: identifies itself with a descriptive User-Agent, obeys
  `robots.txt` (including `Crawl-delay`), retries 429/5xx with exponential backoff and
  honours `Retry-After`, slows a host down after it signals overload, and sends
  conditional requests.
* **`ratelimit.HostRateLimiter`**: minimum interval per host. BMKG documents a limit of
  60 requests per minute per IP for its forecast API, so that source keeps to one request
  every 1.1 seconds.
* **`store.Store`**: SQLite with four tables: `records` (upserted by content hash),
  `runs` (history and errors), `source_state` (cursors), `http_validators` (ETags).
* **Sources**: small classes that turn one API into records. Adding one is about 60
  lines; see [docs/adding-a-source.md](docs/adding-a-source.md).

## Being a good citizen

* The default User-Agent names the project and links here. If you run nusadata at any
  scale, pass `--user-agent` with your own contact details.
* If `robots.txt` cannot be read because the server errors, the host is skipped for that
  run rather than assumed open.
* Keep `--every` reasonable. BMKG's earthquake feeds change a few times a day; polling
  every 5 minutes is plenty.
* Credit the publisher. BMKG asks that apps which show its data name BMKG as the source;
  `nusadata collect` prints the attribution line for each source.
* The CKAN source collects catalogue metadata only. Check each dataset's own licence
  before you reuse its files.

## Development

```bash
pip install -e ".[dev]"
pytest          # offline; every HTTP call goes to a mock transport
ruff check . && ruff format --check .
```

The test fixtures are synthetic files in the documented shape of each API, not copies of
real responses. Portal addresses and response shapes can change; if a source breaks,
the run is recorded with its error in `nusadata status`.

## License

MIT
