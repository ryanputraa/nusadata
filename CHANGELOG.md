# Changelog

All notable changes to this project are written down here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and versions follow
[Semantic Versioning](https://semver.org/).

## [Unreleased]

### Changed

- Renamed the project from nusadata to Magpie (repository `ryanputraa/rb-magpie`).
  The distribution is now `rb-magpie` (`pip install "rb-magpie[mcp]"`), the import
  package `rb_magpie`, the commands `magpie` and `magpie-mcp`, and the environment
  variables `MAGPIE_DB` and `MAGPIE_CKAN_PORTALS`; the old variables are no longer read.
  The default database is `magpie.db`, the User-Agent starts with `magpie/` and the MCP
  server introduces itself to clients as `magpie`.

### Fixed

- `collect ckan --base-url URL` without `--portal` no longer files the portal's
  datasets and cursor under the `kaltim` preset, which mixed two portals' records and
  could stop the walk early at Kalimantan Timur's newest date. A custom portal is now
  named after its address (`opendata.jabarprov.go.id`), or after the preset whose URL
  it is.
- Amounts too large to round or write in words (such as `1e30`) raise `ValueError`
  from `terbilang`, `terbilang_rupiah`, `format_rupiah` and `calculate_ppn`, as
  documented, instead of `decimal.InvalidOperation` or `Overflow`; `magpie terbilang`
  and `magpie ppn` report them with exit code 2 instead of a traceback.
- A run stopped with Ctrl+C is recorded as an `interrupted` error instead of staying
  `running` in `magpie status` for good.
- A forecast slot whose only time is a local time written with its UTC offset is no
  longer shifted by that offset when it is converted to UTC.

## [0.1.0] - 2026-12-16

First public release.

### Collectors

- `bmkg-quakes`: BMKG's latest, recent M5+ and felt earthquake feeds, merged into one
  record per event. Times are stored in UTC (`occurred_at`) with the local time and zone
  BMKG quoted (`local_datetime`, `local_zone`: WIB, WITA or WIT). Coordinates, depth,
  magnitude (including comma decimals), tsunami text and felt reports are parsed into
  fields; out-of-range coordinates are rejected.
- `bmkg-weather`: BMKG's 3-day village forecast in 3-hour steps for any `adm4` code.
- `ckan`: dataset catalogue of any CKAN portal, with presets for Kalimantan Timur, Aceh
  and BNPB, walked incrementally by `metadata_modified`.
- A field that is blank in a later fetch no longer erases what an earlier run stored for
  the same quake (events age out of BMKG's feeds and each feed carries different detail).

### Politeness

- `PoliteClient` reads `robots.txt` (and `Crawl-delay`), spaces requests per host,
  retries timeouts, 408, 429 and 5xx with capped, jittered backoff, and sends conditional
  requests.
- A `Retry-After` longer than two minutes is not waited out: the request fails and the
  host is left alone until that time. HTTP-date values without a zone are read as UTC.
- ETags are saved only after a run's records are stored, so a failed run can't make the
  next run skip data it never saved.
- `robots.txt` answering 429 or 5xx means the host is left alone for ten minutes, and
  a file that was read is re-read after 24 hours, so `watch` and the MCP server follow
  changes without shunning a host for good after one bad answer.

### Storage and exports

- SQLite store with a versioned schema and migrations; run history now records requests
  and 304s. A read-only mode refuses missing or foreign files instead of creating them.
- `export` writes CSV, JSON Lines or GeoJSON, with `--since`, `--until` and `--limit`;
  time filters are compared as UTC times rather than as strings.

### CLI

- `sources`, `collect`, `watch`, `export`, `status`, plus the offline helpers
  `terbilang`, `ppn` and `npwp`, and `mcp` to start the MCP server.
- `--db` and `-v` work before or after the subcommand, and `$MAGPIE_DB` sets the
  default database. Bad options fail before any request is made, with exit code 2.

### Offline helpers

- `rb_magpie.rupiah`: numbers and rupiah amounts in Indonesian words (terbilang) up to
  999 triliun, with decimals and sen, and rupiah formatting.
- `rb_magpie.tax`: PPN under the rules in force since 1 January 2025 (12%, on a tax base
  of 11/12 of the price for most goods, or on the full price for goods subject to PPnBM),
  forwards or from a tax-inclusive price; NPWP, NIK-as-NPWP and NITKU format checks.

### MCP server

- An optional MCP server (`pip install "rb-magpie[mcp]"`, then `magpie mcp` or
  `magpie-mcp`) with read-only tools for earthquakes, forecasts, CKAN dataset search,
  terbilang, PPN and NPWP checks, and the records collected into the local database.
- It started as an earlier, separate prototype. For this release it was ported into
  Magpie and rebuilt on Magpie's own collectors and HTTP client, behind a short-lived
  in-memory cache (`CachingClient`) that revalidates with ETags.

### Project

- Type-checked with `mypy --strict` and shipped with `py.typed`; Python 3.11 to 3.13.
- Tests run offline against synthetic fixtures; CI runs lint, types, tests with
  coverage, a core-only install without the MCP extra, and a wheel build. Tagging `v*`
  builds the sdist and wheel and attaches them to a GitHub release.

[0.1.0]: https://github.com/ryanputraa/rb-magpie/releases/tag/v0.1.0
