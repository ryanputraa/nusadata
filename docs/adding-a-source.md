# Adding a source

A source is a class with a `name`, some descriptive fields and one method,
`collect(client, cursor)`, that returns a `CollectResult`.

```python
from nusadata.sources.base import CollectResult, Source


class HolidayCalendar(Source):
    name = "example-holidays"
    title = "Public holidays from an example portal"
    homepage = "https://example.go.id/holidays"
    attribution = "Source: Example portal"
    host_intervals = {"example.go.id": 2.0}  # be gentler than the default

    def collect(self, client, cursor=None):
        resp = client.get("https://example.go.id/api/holidays.json")
        if resp.not_modified:  # the server answered 304: nothing changed
            return CollectResult(cursor=cursor, pages=1, skipped_not_modified=1)
        records = [
            {"id": item["date"], "occurred_at": item["date"], "name": item["name"]}
            for item in resp.json()
        ]
        return CollectResult(records=records, cursor=cursor, pages=1)
```

Then add it to `REGISTRY` in `src/nusadata/sources/__init__.py`.

Rules of thumb:

1. **Stable ids.** Build `id` from what identifies the thing in the real world (an event
   time and place, a dataset id), never from the position in a list.
2. **`occurred_at` in UTC ISO 8601.** It is indexed and used by `export --since`.
3. **Use the cursor to stop early.** If the API can sort newest first, stop at the first
   item at or before the cursor, as the CKAN source does.
4. **Fixtures, not live calls, in tests.** Write a small synthetic sample in the shape of
   the API and serve it with the `FakeServer` in `tests/conftest.py`.
5. **Respect the publisher.** Check the site's terms and `robots.txt`, and set
   `attribution` to what the publisher asks for.
