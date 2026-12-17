# Adding a source

A source is a class with a `name`, some descriptive fields and one method,
`collect(client, cursor)`, that returns a `CollectResult`.

```python
from typing import Any, ClassVar

from rb_magpie.http import HttpClient
from rb_magpie.sources.base import CollectResult, Source


class HolidayCalendar(Source):
    name = "example-holidays"
    title = "Public holidays from an example portal"
    homepage = "https://example.go.id/holidays"
    attribution = "Source: Example portal"
    host_intervals: ClassVar[dict[str, float]] = {"example.go.id": 2.0}  # gentler than 1 s
    accepts = frozenset({"year"})  # options get_source() may pass in

    def __init__(self, **options: Any) -> None:
        super().__init__(**options)
        self.year = int(options.get("year") or 2026)  # validate here, before any request

    def collect(self, client: HttpClient, cursor: str | None = None) -> CollectResult:
        resp = client.get("https://example.go.id/api/holidays.json", params={"year": self.year})
        if resp.not_modified:  # the server answered 304: nothing changed
            return CollectResult(cursor=cursor, pages=1, skipped_not_modified=1)
        result = CollectResult(cursor=cursor, pages=1)
        result.records.extend(
            {"id": item["date"], "occurred_at": item["date"], "name": item["name"]}
            for item in resp.json()
        )
        return result
```

Then add it to `REGISTRY` in `src/rb_magpie/sources/__init__.py`. If it takes options,
add matching flags to `magpie collect` in `cli.py` and to `_source_options`.

`client` is anything with the `HttpClient` interface: the CLI passes a `PoliteClient`
(robots.txt, per-host spacing, retries, conditional GETs) and the MCP server passes a
`CachingClient` wrapped around one. Never create your own `httpx` client in a source.

Rules of thumb:

1. **Stable ids.** Build `id` from what identifies the thing in the real world (an event
   time and place, a dataset id), never from the position in a list.
2. **`occurred_at` in UTC ISO 8601** (`2026-12-12T03:21:33+00:00`). It is indexed and used
   by `export --since/--until`. Keep the local time alongside if the publisher gives one
   (`rb_magpie.timezones` knows WIB, WITA and WIT).
3. **Use the cursor to stop early.** If the API can sort newest first, stop at the first
   item at or before the cursor, as the CKAN source does, and only move the cursor once a
   walk has finished.
4. **Feeds that show the same item with more or less detail** (BMKG's quake feeds do) set
   `merge_updates = True`, so a blank field never erases what an earlier run stored.
5. **Type your records.** A `TypedDict` (import it from `rb_magpie._typing`) documents the
   fields and lets the MCP server describe them in its output schemas.
6. **Fixtures, not live calls, in tests.** Write a small synthetic sample in the shape of
   the API and serve it with the `FakeServer` in `tests/conftest.py`.
7. **Respect the publisher.** Check the site's terms and `robots.txt`, and set
   `attribution` to what the publisher asks for.
