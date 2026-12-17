# Magpie

[![ci](https://github.com/ryanputraa/rb-magpie/actions/workflows/ci.yml/badge.svg)](https://github.com/ryanputraa/rb-magpie/actions/workflows/ci.yml)

Polite, incremental collectors for Indonesian public open data: BMKG earthquakes and village
forecasts, and the dataset catalogues of CKAN open-data portals. Records land in SQLite
and export to CSV, JSON Lines or GeoJSON. The same package carries offline helpers for
everyday Indonesian paperwork (terbilang, PPN, NPWP checks) and an optional
[MCP](https://modelcontextprotocol.io) server, so MCP clients can ask the same sources
questions directly.

It behaves the way a crawler pointed at public services should: it reads `robots.txt`
before it touches a host, paces itself per host, backs off when a server says it is busy,
uses `ETag` / `Last-Modified` so unchanged feeds are not downloaded twice, and keeps a
cursor so each run only picks up what is new.

> **Ringkasan.** Magpie mengumpulkan data terbuka Indonesia (gempa bumi dan prakiraan
> cuaca BMKG, serta katalog dataset portal CKAN seperti Satu Data) secara sopan dan
> bertahap ke SQLite, lalu mengekspornya ke CSV, JSON Lines atau GeoJSON. Ada juga
> perintah luring untuk terbilang, PPN (aturan 2025) dan cek format NPWP, serta server
> MCP opsional. Cantumkan BMKG sebagai sumber data bila Anda menampilkan datanya.

## Contents

- [Data sources](#data-sources)
- [Install](#install)
- [Quick start](#quick-start)
- [CLI reference](#cli-reference)
- [Records and exports](#records-and-exports)
- [Python API](#python-api)
- [MCP server](#mcp-server)
- [Terbilang, PPN and NPWP](#terbilang-ppn-and-npwp)
- [Being a good citizen](#being-a-good-citizen)
- [FAQ and limitations](#faq-and-limitations)
- [Development](#development)

## Data sources

| Source | What you get | Publisher |
| --- | --- | --- |
| `bmkg-quakes` | The latest earthquake, the 15 most recent M5+ events and the 15 most recent felt events, merged into one record per event | [BMKG, gempabumi](https://data.bmkg.go.id/gempabumi/) |
| `bmkg-weather` | 3-day forecast in 3-hour steps for any village, by its `adm4` code | [BMKG, prakiraan cuaca](https://data.bmkg.go.id/prakiraan-cuaca/) |
| `ckan` | Dataset catalogue of any [CKAN](https://docs.ckan.org/en/latest/api/) portal: titles, descriptions, licences, tags and every file with its format and URL | the portal's owner |

The CKAN source has presets for three portals; any other CKAN portal works with
`--base-url`:

| Preset | Portal |
| --- | --- |
| `kaltim` | [Satu Data Kalimantan Timur](https://data.kaltimprov.go.id) |
| `aceh` | [Satu Data Aceh](https://data.acehprov.go.id) |
| `bnpb` | [BNPB](https://data.bnpb.go.id) (Badan Nasional Penanggulangan Bencana) |

**Terms and attribution.** BMKG publishes these feeds for public use and asks that
whoever uses them credit BMKG as the source and show that credit in their application.
`magpie collect` prints the line, and every MCP result built on BMKG data carries it in
an `attribution` field:

```text
Sumber data: BMKG (Badan Meteorologi, Klimatologi, dan Geofisika)
```

BMKG's forecast page also sets an access limit of 60 requests per minute per IP, so the
weather source keeps to one request every 1.1 seconds. The CKAN source collects catalogue
metadata only; each dataset carries its own licence, which you should check before
reusing its files. Read the publishers' pages linked above for their current terms;
Magpie does not change them.

## Install

Magpie needs Python 3.11 or newer. It is not on PyPI; install it from GitHub:

```bash
pip install "rb-magpie @ git+https://github.com/ryanputraa/rb-magpie"          # collectors, CLI
pip install "rb-magpie[mcp] @ git+https://github.com/ryanputraa/rb-magpie"     # plus the MCP server
```

Each [GitHub release](https://github.com/ryanputraa/rb-magpie/releases) also has a wheel
you can install directly (`pip install "rb_magpie-0.1.0-py3-none-any.whl[mcp]"`).

The distribution is called `rb-magpie`, because `magpie` was already taken on PyPI. It
installs the `magpie` command (and `magpie-mcp` with the `mcp` extra), and the Python
package imports as `rb_magpie`.

The core package depends only on `httpx` (and `typing_extensions` on Python 3.11). The
`mcp` extra adds the [MCP Python SDK](https://github.com/modelcontextprotocol/python-sdk).

## Quick start

Against the live services:

```bash
magpie collect bmkg-quakes                         # all three earthquake feeds
magpie collect bmkg-weather --adm4 31.71.03.1001   # Gunung Sahari Selatan, Jakarta
magpie collect ckan --portal kaltim --query penduduk
magpie status
magpie export bmkg-quakes --format geojson -o quakes.geojson
```

To see the whole pipeline without touching any server, run the offline demo from a
clone of the repository. It sends every request to an in-process fake server that
answers with the synthetic files in `tests/fixtures`, so the events below are made up.
This is its real output:

```console
$ python examples/offline_demo.py
bmkg-quakes: ok | 3 new, 0 changed, 0 unchanged | 3 request(s), 0 not modified
bmkg-weather: ok | 3 new, 0 changed, 0 unchanged | 1 request(s), 0 not modified
ckan: ok | 2 new, 0 changed, 0 unchanged | 1 request(s), 0 not modified

Second run (nothing new):
bmkg-quakes: ok | 0 new, 0 changed, 3 unchanged | 3 request(s), 0 not modified

Quakes as CSV:
occurred_at,local_datetime,local_zone,magnitude,region
2026-12-12T03:21:33+00:00,2026-12-12T10:21:33+07:00,WIB,4.8,Pusat gempa berada di darat 10 km BaratLaut Tabanan
2026-12-11T13:05:10+00:00,2026-12-11T22:05:10+09:00,WIT,5.6,112 km BaratDaya Kab. Mamberamo Raya
2026-12-09T20:44:02+00:00,2026-12-10T04:44:02+08:00,WITA,5.1,45 km TimurLaut Kab. Tojo Una-Una

Sumber data: BMKG (Badan Meteorologi, Klimatologi, dan Geofisika)
```

(The fake server sends no `ETag`, so the second run downloads the feeds again and finds
nothing new; the real BMKG and CKAN hosts are asked conditionally.) Keep the demo's
database with `--db demo.db` and the rest of the CLI works on it:

```console
$ python examples/offline_demo.py --db demo.db > /dev/null
$ magpie --db demo.db status
source            records  last seen
bmkg-quakes             3  2026-12-16T20:31:25+00:00
bmkg-weather            3  2026-12-16T20:31:23+00:00
ckan                    2  2026-12-16T20:31:23+00:00

recent runs:
  #4    bmkg-quakes    ok     +0 ~0 =3  3 req, 0 not modified  2026-12-16T20:31:23+00:00
  #3    ckan           ok     +2 ~0 =0  1 req, 0 not modified  2026-12-16T20:31:23+00:00
  #2    bmkg-weather   ok     +3 ~0 =0  1 req, 0 not modified  2026-12-16T20:31:21+00:00
  #1    bmkg-quakes    ok     +3 ~0 =0  3 req, 0 not modified  2026-12-16T20:31:18+00:00
```

## CLI reference

`--db PATH` (default `$MAGPIE_DB`, else `magpie.db`) and `-v` (log HTTP activity)
work before or after any command. Bad options exit with code 2 before anything is
fetched; a failed run exits with 1 and is recorded with its error in `status`.

| Command | What it does |
| --- | --- |
| `magpie sources` | List the sources with their homepage and attribution. |
| `magpie collect SOURCE [options]` | Fetch once and store. |
| `magpie watch SOURCE --every 5m [--times N]` | Collect on a schedule (minimum 60 s, with ±10% jitter). |
| `magpie export SOURCE [--format csv\|jsonl\|geojson] [--since T] [--until T] [--limit N] [-o FILE]` | Write stored records, newest first. |
| `magpie status [--runs N]` | Record counts and recent runs. |
| `magpie terbilang NUMBER [--rupiah]` | A number in Indonesian words. |
| `magpie ppn AMOUNT [--mode ppn\|ppn_full\|none] [--includes-tax] [--json]` | PPN on a price. |
| `magpie npwp NUMBER [--json]` | Check an NPWP, NIK-as-NPWP or NITKU (format only). |
| `magpie mcp [--transport stdio\|streamable-http] [--host H] [--port P] [--ckan-portal NAME=URL]` | Run the MCP server. |

Options for `collect` and `watch`:

| Option | Source | Meaning |
| --- | --- | --- |
| `--feed latest\|recent_m5\|felt` | `bmkg-quakes` | Only these feeds (repeatable; default all three). |
| `--adm4 CODE` | `bmkg-weather` | Village code such as `31.71.03.1001` (repeatable, required). |
| `--portal NAME` | `ckan` | A preset portal (default `kaltim`). |
| `--base-url URL` | `ckan` | Any other CKAN portal (named after its host unless `--portal` is given). |
| `--query Q` | `ckan` | Solr query (default `*:*`). |
| `--rows N`, `--max-pages N` | `ckan` | Page size (default 100) and pages per run (default 50). |
| `--user-agent UA` | all | Identify yourself to publishers. |
| `--min-interval S` | all | Seconds between requests to one host (default 1; sources may ask for more). |

`--since` and `--until` take a date (`2026-12-01`) or an ISO 8601 time; a time without
an offset is read as UTC. `--since` is inclusive and `--until` exclusive.

## Records and exports

Each source turns its data into flat records with a stable `id`, so collecting again
updates rows in place instead of duplicating them. An earthquake (from the synthetic
fixtures):

```json
{
  "id": "20261212T032133_-8.52_115.08",
  "occurred_at": "2026-12-12T03:21:33+00:00",
  "local_datetime": "2026-12-12T10:21:33+07:00",
  "local_zone": "WIB",
  "latitude": -8.52,
  "longitude": 115.08,
  "magnitude": 4.8,
  "depth_km": 12.0,
  "region": "Pusat gempa berada di darat 10 km BaratLaut Tabanan",
  "tsunami_potential": false,
  "tsunami_text": "Gempa tidak berpotensi tsunami",
  "felt": [{"mmi": "III-IV", "places": "Tabanan"}, {"mmi": "III", "places": "Denpasar"}, {"mmi": "II", "places": "Badung"}],
  "shakemap_url": "https://data.bmkg.go.id/DataMKG/TEWS/20261212102133.mmi.jpg"
}
```

What BMKG writes as text becomes fields: `"12 km"` becomes `depth_km: 12.0`, `"5,1"`
becomes `5.1`, `"8.52 LS"` becomes a negative latitude, felt reports become a list of MMI
intensity and places, and the tsunami sentence becomes a boolean with the original text
kept. `occurred_at` is always UTC; `local_datetime` and `local_zone` keep the local time
the publisher quoted. Forecast records carry the village's names and coordinates, the
slot's UTC and local time, temperature, humidity, cloud cover, rain, weather (Indonesian,
English and BMKG's code), wind and visibility. CKAN records carry the dataset's portal,
names, description, organisation, licence, tags, times, page URL and files.

Exports:

- **CSV**: `id` and `occurred_at` first, then the other fields; lists and
  objects are written as JSON inside the cell.
- **JSON Lines**: one record per line, as stored.
- **GeoJSON**: a `FeatureCollection` of points for records with `latitude` and
  `longitude` (quakes, forecasts); the other fields become properties.

## Python API

```python
from rb_magpie.http import PoliteClient
from rb_magpie.pipeline import run_source
from rb_magpie.sources import get_source
from rb_magpie.store import Store

with Store("magpie.db") as store, PoliteClient(validator_cache=store) as client:
    summary = run_source(get_source("bmkg-quakes"), store, client)
    print(summary.line())
    for quake in store.iter_records("bmkg-quakes", since="2026-12-01", limit=5):
        print(quake["occurred_at"], quake["magnitude"], quake["region"])
```

Sources can also be used without a store:

```python
from rb_magpie.http import PoliteClient
from rb_magpie.sources.bmkg_weather import BmkgWeather
from rb_magpie.sources.ckan import CkanCatalog

with PoliteClient() as client:
    forecast = BmkgWeather(adm4="31.71.03.1001").collect(client).records
    total, datasets = CkanCatalog(portal="kaltim").search(client, "penduduk", rows=5)
```

And the offline helpers are plain functions:

```python
from rb_magpie.rupiah import format_rupiah, terbilang_rupiah
from rb_magpie.tax import calculate_ppn, check_npwp

terbilang_rupiah(1250000)  # 'satu juta dua ratus lima puluh ribu rupiah'
format_rupiah("1250000.5")  # 'Rp 1.250.000,50'
calculate_ppn(7500000)["total"]  # '8325000'
check_npwp("01.234.567.8-901.000")["npwp16"]  # '0012345678901000'
```

The package is typed (`py.typed`) and checked with `mypy --strict`. To add a source, see
[docs/adding-a-source.md](docs/adding-a-source.md).

## MCP server

With the `mcp` extra installed, `magpie mcp` (or the `magpie-mcp` command, which
takes the same options) runs an MCP server over stdio. Every tool is read-only and
returns structured JSON with an output schema.

| Tool | What it does | Data |
| --- | --- | --- |
| `latest_earthquake` | The most recent quake: time (UTC and local), magnitude, depth, location, tsunami potential, where it was felt, shakemap | BMKG |
| `recent_earthquakes` | The recent M5+ quakes or the recent felt quakes, filtered by magnitude or by a region or felt place | BMKG |
| `weather_forecast` | A village's forecast in 3-hour steps, from the step running now, for 3 to 72 hours | BMKG |
| `list_portals` | The CKAN portals the server may search | config |
| `search_datasets` | Search one portal; each result lists its files | CKAN |
| `get_dataset` | One dataset in full | CKAN |
| `rupiah_in_words` | Terbilang for a rupiah amount | offline |
| `calculate_ppn` | PPN on a price, forwards or from a tax-inclusive total | offline |
| `check_npwp` | NPWP, NIK-as-NPWP or NITKU format check and conversion | offline |
| `collected_records` | Records stored by `magpie collect` / `watch` in the database given by `--db` | local |

There is also an `earthquake_briefing` prompt that puts the earthquake tools together
into a short briefing for an area.

Most MCP clients that start local servers take a configuration block like this (check
your client's documentation for where it goes):

```json
{
  "mcpServers": {
    "magpie": {
      "command": "magpie-mcp",
      "args": ["--db", "/absolute/path/to/magpie.db"]
    }
  }
}
```

Use an absolute `--db` path, since a client may start the server from any directory. If
`magpie-mcp` is not on the client's `PATH`, give the full path to it (for example the
`bin` directory of the virtual environment you installed into).

To serve over HTTP instead (the MCP endpoint is then `http://HOST:PORT/mcp`):

```bash
magpie mcp --transport streamable-http --host 127.0.0.1 --port 8000
```

The HTTP transport has no authentication of its own; keep it on localhost or put it
behind something that has.

Only the listed CKAN portals can be searched, so a client can't point the server at an
arbitrary address. Add portals with `--ckan-portal name=https://host` (repeatable) or
`MAGPIE_CKAN_PORTALS="name=https://host,other=https://host2"`; only `https://` URLs
are accepted.

Remote tools fetch through the same `PoliteClient` as the collectors, behind an
in-memory cache: quake feeds are reused for a minute, forecasts for half an hour and
CKAN answers for ten minutes, and stale entries are revalidated with their `ETag`. A
client asking the same question many times a minute costs the publisher at most one
small request per window. The server retries less and gives up sooner than the
collectors, because someone is waiting for the answer, and a host that asks for a long
pause (`Retry-After`) is left alone for that long.

A `weather_forecast` call with `{"adm4": "31.71.03.1001", "hours": 6}`, answered from
the synthetic fixtures (one slot shown):

```json
{
  "adm4": "31.71.03.1001",
  "village": "Gunung Sahari Selatan",
  "district": "Kemayoran",
  "regency": "Kota Adm. Jakarta Pusat",
  "province": "DKI Jakarta",
  "latitude": -6.1663,
  "longitude": 106.8412,
  "slots": [
    {
      "occurred_at": "2026-12-12T06:00:00+00:00",
      "local_datetime": "2026-12-12T13:00:00+07:00",
      "local_zone": "WIB",
      "weather": "Berawan",
      "weather_en": "Mostly Cloudy",
      "weather_code": 3,
      "temperature_c": 32.0,
      "humidity_pct": 66.0,
      "cloud_cover_pct": 81.0,
      "precipitation_mm": 0.2,
      "wind_from": "NW",
      "wind_to": null,
      "wind_speed_kmh": 9.4,
      "visibility": "> 10 km"
    }
  ],
  "attribution": "Sumber data: BMKG (Badan Meteorologi, Klimatologi, dan Geofisika)"
}
```

## Terbilang, PPN and NPWP

These work offline, from the CLI, the Python API and the MCP server. They are
calculators, not tax advice.

```console
$ magpie terbilang 1250000 --rupiah
satu juta dua ratus lima puluh ribu rupiah
$ magpie terbilang 2001.05
dua ribu satu koma nol lima
$ magpie ppn 7500000
price     Rp 7.500.000
tax base  Rp 6.875.000
PPN       Rp 825.000
total     Rp 8.325.000
          delapan juta tiga ratus dua puluh lima ribu rupiah

PPN 12% of a tax base (DPP nilai lain) of 11/12 of the price under PMK 131/2024, i.e. 11% of the price. The rule for most goods and services since 1 January 2025.
$ magpie npwp 01.234.567.8-901.000
valid format (npwp15)
npwp16            0012345678901000
npwp15_formatted  01.234.567.8-901.000
branch_code       000
Old 15-digit format. For a company, government body or non-resident the 16-digit NPWP is 0 followed by these digits; a resident individual uses their NIK instead, which can't be derived from this number.
```

- **Terbilang** handles whole numbers up to 999 triliun, negatives (`minus ...`), the
  irregular forms (`sepuluh`, `sebelas`, `seratus`, `seribu`) and decimals, read digit by
  digit after `koma`. `--rupiah` rounds to sen and says `rupiah` (and `sen`).
- **PPN.** UU No. 7 Tahun 2021 (UU HPP) set the rate at 12% from 1 January 2025. Under
  PMK No. 131 Tahun 2024, most goods and services are taxed at 12% of a tax base (DPP
  nilai lain) of 11/12 of the price, which is 11% of the price (`--mode ppn`, the
  default). Goods also subject to PPnBM are taxed at 12% of the full price from
  February 2025 (`--mode ppn_full`). `--includes-tax` splits a final price back into
  price and PPN. Special regimes under other regulations are not modelled, and amounts
  are rounded to whole rupiah, half up.
- **NPWP.** Since the move to 16 digits (PMK 112/PMK.03/2022) a resident individual's
  NPWP is their NIK, other taxpayers use `0` plus their old 15 digits, and a place of
  business has a 22-digit NITKU. The check covers length, the old branch code and a NIK's
  plausibility (province, date of birth, serial). Whether a number is registered can only
  be confirmed with DJP.

## Being a good citizen

- The default User-Agent names the project and links here. If you run Magpie at any
  scale, pass `--user-agent` with your own contact details.
- `robots.txt` is read once per host, obeyed (including `Crawl-delay`) and re-read after
  a day. If it can't be read because the server errors or rate-limits, the host is left
  alone for ten minutes rather than assumed open; a missing `robots.txt` (404) allows
  everything.
- Requests to one host are spaced at least a second apart (1.1 s for BMKG's forecast
  API). A 429 or 503 doubles that host's interval, up to a minute, for as long as the
  process runs.
- Timeouts, 408, 429 and 5xx are retried with capped, jittered exponential backoff.
  A short `Retry-After` is waited out; a long one (over two minutes) ends the request
  and the host is left alone until then.
- Conditional requests (`If-None-Match`, `If-Modified-Since`) mean an unchanged feed
  costs a 304. Validators are saved only after the records they cover are stored.
- Keep `watch --every` reasonable. BMKG's earthquake feeds change a few times a day;
  every 5 minutes is plenty, and the command refuses anything under a minute.

## FAQ and limitations

**Why is a quake in Bali marked WIB?** `local_zone` is the zone BMKG quoted in the feed,
and BMKG commonly quotes WIB for events anywhere in the country. `occurred_at` (UTC) is
the time to compare and sort by.

**Where do I find an `adm4` code?** It is the village code (kode wilayah) from
Kemendagri's list of regions, `NN.NN.NN.NNNN`, which BMKG uses as-is. The forecast API
answers only for villages (desa/kelurahan), not districts or regencies.

**How far back can I go?** BMKG's feeds hold only recent events (about 15 per feed) and
a forecast covers three days. Magpie keeps everything it has seen, so history starts
when you start collecting; run `watch` (or a scheduler) to build it up.

**What happens when a publisher changes its API?** Parsing is defensive: missing fields
become `null`, malformed items are skipped, and a run that fails is recorded with its
error in `magpie status` instead of storing partial data. Portal addresses and
response shapes do change; open an issue if a source breaks.

**Does the CKAN source download the datasets?** No, only catalogue metadata (including
each file's URL). Check each dataset's licence before reusing its files.

**Is the database safe to read while `watch` runs?** Yes. It uses SQLite in WAL mode,
and `export` and the MCP server open it read-only.

**Were the commands in this README run against the live services?** The offline demo,
`status`, the helper commands and the MCP example above were run as shown, against the
bundled synthetic fixtures. The test suite never contacts BMKG or any portal, so how
the live services answer on a given day is not something it checks.

## Development

```bash
git clone https://github.com/ryanputraa/rb-magpie && cd rb-magpie
python -m venv .venv && . .venv/bin/activate
pip install -e ".[dev]"
pytest -q --cov          # offline: every HTTP call goes to a mock transport
ruff check . && ruff format --check .
mypy
python -m build          # sdist and wheel in dist/
```

The test fixtures are synthetic files in the documented shape of each API, not copies of
real responses. CI runs on Python 3.11, 3.12 and 3.13, checks a core install without the
MCP extra, and builds the wheel. Pushing a `v*` tag builds the sdist and wheel and
attaches them to a GitHub release. Changes are listed in [CHANGELOG.md](CHANGELOG.md).

## License

[MIT](LICENSE)
