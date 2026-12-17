"""Dataset catalogues of Indonesian open-data portals that run CKAN.

Several regional "Satu Data" portals expose the standard CKAN Action API. The collector
walks ``package_search`` newest-first and stops once it reaches datasets it has already
seen, so repeat runs only download the first page or two. :meth:`CkanCatalog.search` and
:meth:`CkanCatalog.show` answer one-off questions with the same normalized records.

Portals differ in small ways, which this module allows for:

* ``result.count`` is missing on some installations, so the end of the catalogue is
  detected from a short or empty page instead;
* a portal that ignores ``sort`` is noticed from the order of what it returns, and is
  then walked in full instead of stopping at the first known dataset;
* errors come back as HTTP 400/404/409 with a JSON body, or as ``success: false``;
* timestamps are UTC without an offset (``2026-12-01T10:00:00.123456``); records store
  them with ``+00:00`` so they sort and filter like the other sources.
"""

from __future__ import annotations

import json
import logging
import re
from datetime import datetime
from typing import Any
from urllib.parse import urlsplit

from .._typing import TypedDict
from ..http import FetchError, HttpClient
from ..timezones import to_utc_iso
from .base import CollectResult, Source

log = logging.getLogger(__name__)

PORTALS = {
    "kaltim": "https://data.kaltimprov.go.id",
    "aceh": "https://data.acehprov.go.id",
    "bnpb": "https://data.bnpb.go.id",
}
_PORTAL_NAME = re.compile(r"^[a-z0-9][a-z0-9-]{0,30}$")


class CkanError(RuntimeError):
    """The portal answered, but with an error (``success: false`` or a 4xx with a message)."""


class ResourceRecord(TypedDict):
    id: str | None
    name: str | None
    format: str | None
    url: str | None
    modified_at: str | None


class DatasetRecord(TypedDict):
    id: str
    occurred_at: str | None
    portal: str
    dataset_id: str
    name: str | None
    title: str | None
    description: str
    organization: str | None
    license: str | None
    tags: list[str]
    created_at: str | None
    modified_at: str | None
    url: str
    resource_count: int
    formats: list[str]
    resources: list[ResourceRecord]


def parse_portals(spec: str) -> dict[str, str]:
    """Parse ``"name=https://host,other=https://host2"``; bad entries are skipped.

    Only ``https://`` URLs and short lowercase names are accepted.
    """
    portals: dict[str, str] = {}
    for entry in spec.split(","):
        name, _, url = entry.strip().partition("=")
        name, url = name.strip().lower(), url.strip().rstrip("/")
        if _PORTAL_NAME.match(name) and url.startswith("https://") and len(url) > len("https://"):
            portals[name] = url
    return portals


def parse_time(value: Any) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value).strip())
    except ValueError:
        return None
    return parsed


def _utc(value: Any) -> str | None:
    """A CKAN timestamp as UTC ISO 8601; unparseable values are passed through as text."""
    parsed = parse_time(value)
    if parsed is not None:
        return to_utc_iso(parsed)
    return str(value) if value else None


def _text(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    return value.strip() or None


def _dict(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _dicts(value: Any) -> list[dict[str, Any]]:
    return [item for item in value if isinstance(item, dict)] if isinstance(value, list) else []


def _count(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    return int(value) if isinstance(value, str) and value.isdigit() else None


def normalize(portal: str, pkg: dict[str, Any], base_url: str) -> DatasetRecord:
    org = _dict(pkg.get("organization"))
    resources = _dicts(pkg.get("resources"))
    occurred = parse_time(pkg.get("metadata_modified"))
    dataset_id = str(pkg["id"])
    name = _text(pkg.get("name"))
    return {
        "id": f"{portal}:{dataset_id}",
        "occurred_at": to_utc_iso(occurred) if occurred else None,
        "portal": portal,
        "dataset_id": dataset_id,
        "name": name,
        "title": _text(pkg.get("title")),
        "description": (pkg.get("notes") or "").strip(),
        "organization": _text(org.get("title")) or _text(org.get("name")),
        "license": _text(pkg.get("license_title")) or _text(pkg.get("license_id")),
        "tags": sorted({str(t["name"]) for t in _dicts(pkg.get("tags")) if t.get("name")}),
        "created_at": _utc(pkg.get("metadata_created")),
        "modified_at": _utc(pkg.get("metadata_modified")),
        "url": f"{base_url.rstrip('/')}/dataset/{name or dataset_id}",
        "resource_count": len(resources),
        "formats": sorted({(r.get("format") or "").strip().upper() for r in resources} - {""}),
        "resources": [
            {
                "id": _text(r.get("id")),
                "name": _text(r.get("name")),
                "format": (r.get("format") or "").strip().upper() or None,
                "url": _text(r.get("url")),
                "modified_at": _utc(r.get("last_modified") or r.get("metadata_modified")),
            }
            for r in resources
        ],
    }


def _error_message(error: Any) -> str:
    if isinstance(error, dict):
        message = error.get("message")
        kind = error.get("__type")
        details = {k: v for k, v in error.items() if k not in {"message", "__type"}}
        parts = [str(p) for p in (kind, message) if p]
        if details:
            parts.append(str(details))
        return ": ".join(parts) or "unknown error"
    return str(error) if error else "unknown error"


class CkanCatalog(Source):
    name = "ckan"
    title = "Dataset catalogue of a CKAN open-data portal"
    homepage = "https://docs.ckan.org/en/latest/api/"
    attribution = "Metadata from the portal's CKAN API; check each dataset's own licence."
    accepts = frozenset({"portal", "base_url", "query", "rows", "max_pages"})

    def __init__(self, **options: Any) -> None:
        super().__init__(**options)
        portal = options.get("portal") or (None if options.get("base_url") else "kaltim")
        base_url = options.get("base_url") or PORTALS.get(str(portal))
        if not base_url:
            raise ValueError(
                f"unknown portal {portal!r}; pass --base-url or one of: {', '.join(PORTALS)}"
            )
        if not str(base_url).startswith(("https://", "http://")):
            raise ValueError(f"base URL must start with https:// or http://, got {base_url!r}")
        self.base_url = str(base_url).rstrip("/")
        if portal is None:
            # Name a custom portal after its address (or the preset it matches), so its
            # record ids and cursor never mix with another portal's.
            presets = {url: name for name, url in PORTALS.items()}
            parts = urlsplit(self.base_url)
            portal = presets.get(self.base_url) or parts.netloc.lower() + parts.path
        self.portal = str(portal)
        self.rows = int(options.get("rows") or 100)
        self.max_pages = int(options.get("max_pages") or 50)
        self.query = options.get("query") or "*:*"
        if self.rows < 1 or self.max_pages < 1:
            raise ValueError("rows and max_pages must be at least 1")

    def _action(self, client: HttpClient, action: str, params: dict[str, Any]) -> Any:
        """Call a CKAN action and return its ``result``, raising CkanError on API errors."""
        url = f"{self.base_url}/api/3/action/{action}"
        try:
            body = client.get(url, params=params, conditional=False).json()
        except FetchError as exc:
            # CKAN reports bad queries and missing datasets as 4xx with a JSON error body.
            if exc.status is not None and 400 <= exc.status < 500 and exc.body:
                try:
                    error = json.loads(exc.body).get("error")
                except (ValueError, AttributeError):
                    raise exc from None
                raise CkanError(f"{self.portal}: {_error_message(error)}") from exc
            raise
        if not isinstance(body, dict) or not body.get("success", False):
            error = body.get("error") if isinstance(body, dict) else body
            raise CkanError(f"{self.portal}: {_error_message(error)}")
        return body.get("result")

    def _records(self, packages: Any) -> list[DatasetRecord]:
        return [
            normalize(self.portal, pkg, self.base_url) for pkg in _dicts(packages) if pkg.get("id")
        ]

    def search(
        self, client: HttpClient, query: str, rows: int = 10
    ) -> tuple[int, list[DatasetRecord]]:
        """Full-text search: ``(total matches, first rows datasets)``, by relevance."""
        result = _dict(self._action(client, "package_search", {"q": query, "rows": rows}))
        records = self._records(result.get("results"))[:rows]  # some portals ignore rows
        total = _count(result.get("count"))
        return (len(records) if total is None else total), records

    def show(self, client: HttpClient, dataset: str) -> DatasetRecord:
        """One dataset by name or id."""
        result = self._action(client, "package_show", {"id": dataset})
        records = self._records([result])
        if not records:
            raise CkanError(f"{self.portal}: dataset {dataset!r} came back without an id")
        return records[0]

    def collect(self, client: HttpClient, cursor: str | None = None) -> CollectResult:
        result = CollectResult()
        known = parse_time(cursor)
        known_utc = to_utc_iso(known) if known else None
        start = 0
        newest: str | None = None
        previous: str | None = None
        ordered = True  # does the portal really return newest first?
        complete = False
        while result.pages < self.max_pages:
            page = self._action(
                client,
                "package_search",
                {
                    "q": self.query,
                    "sort": "metadata_modified desc",
                    "rows": self.rows,
                    "start": start,
                },
            )
            result.pages += 1
            page = _dict(page)
            packages = _dicts(page.get("results"))
            reached_known = False
            for pkg in packages:
                modified_dt = parse_time(pkg.get("metadata_modified"))
                modified = to_utc_iso(modified_dt) if modified_dt else None
                if modified is not None:
                    if previous is not None and modified > previous and ordered:
                        ordered = False
                        log.warning(
                            "%s ignores sort=metadata_modified; walking the whole catalogue",
                            self.base_url,
                        )
                    previous = modified
                    newest = max(newest or modified, modified)
                    if known_utc and modified <= known_utc:
                        reached_known = True
                        continue  # already stored by an earlier run
                if not pkg.get("id"):
                    log.warning("skipping a dataset without an id on %s", self.base_url)
                    continue
                result.records.append(normalize(self.portal, pkg, self.base_url))
            start += len(packages)
            total = _count(page.get("count"))
            at_end = not packages or (
                start >= total if total is not None else len(packages) < self.rows
            )
            if at_end or (reached_known and ordered):
                complete = True
                break
        # Only move the cursor once we have walked back to known data; a run cut short by
        # max_pages keeps the old cursor so the next run fills the gap (upserts dedupe).
        if complete:
            result.cursor = max(filter(None, [newest, known_utc]), default=None)
        else:
            result.cursor = cursor
        return result
