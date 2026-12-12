"""Dataset catalogues of Indonesian open-data portals that run CKAN.

Several regional "Satu Data" portals expose the standard CKAN Action API. This source
walks ``package_search`` newest-first and stops once it reaches datasets it has already
seen, so repeat runs only download the first page or two.
"""

from __future__ import annotations

from typing import Any

from ..http import PoliteClient
from .base import CollectResult, Source

PORTALS = {
    "kaltim": "https://data.kaltimprov.go.id",
    "aceh": "https://data.acehprov.go.id",
    "bnpb": "https://data.bnpb.go.id",
}


def normalize(portal: str, pkg: dict[str, Any], base_url: str) -> dict[str, Any]:
    org = pkg.get("organization") or {}
    resources = pkg.get("resources") or []
    return {
        "id": f"{portal}:{pkg['id']}",
        "occurred_at": pkg.get("metadata_modified"),
        "portal": portal,
        "dataset_id": pkg["id"],
        "name": pkg.get("name"),
        "title": pkg.get("title"),
        "description": (pkg.get("notes") or "").strip(),
        "organization": org.get("title") or org.get("name"),
        "license": pkg.get("license_title") or pkg.get("license_id"),
        "tags": sorted(t.get("name", "") for t in pkg.get("tags") or [] if t.get("name")),
        "created_at": pkg.get("metadata_created"),
        "modified_at": pkg.get("metadata_modified"),
        "url": f"{base_url.rstrip('/')}/dataset/{pkg.get('name') or pkg['id']}",
        "resource_count": len(resources),
        "formats": sorted({(r.get("format") or "").upper() for r in resources} - {""}),
        "resources": [
            {
                "id": r.get("id"),
                "name": r.get("name"),
                "format": (r.get("format") or "").upper() or None,
                "url": r.get("url"),
                "modified_at": r.get("last_modified") or r.get("metadata_modified"),
            }
            for r in resources
        ],
    }


class CkanCatalog(Source):
    name = "ckan"
    title = "Dataset catalogue of a CKAN open-data portal"
    homepage = "https://docs.ckan.org/en/latest/api/"
    attribution = "Metadata from the portal's CKAN API; check each dataset's own licence."

    def __init__(self, **options: Any) -> None:
        super().__init__(**options)
        portal = options.get("portal") or "kaltim"
        base_url = options.get("base_url") or PORTALS.get(portal)
        if not base_url:
            raise ValueError(
                f"unknown portal {portal!r}; pass --base-url or one of: {', '.join(PORTALS)}"
            )
        self.portal = portal
        self.base_url = base_url.rstrip("/")
        self.rows = int(options.get("rows") or 100)
        self.max_pages = int(options.get("max_pages") or 50)
        self.query = options.get("query") or "*:*"

    def collect(self, client: PoliteClient, cursor: str | None = None) -> CollectResult:
        url = f"{self.base_url}/api/3/action/package_search"
        result = CollectResult()
        start = 0
        newest: str | None = None
        complete = False
        while result.pages < self.max_pages:
            resp = client.get(
                url,
                params={
                    "q": self.query,
                    "sort": "metadata_modified desc",
                    "rows": self.rows,
                    "start": start,
                },
                conditional=False,
            )
            result.pages += 1
            body = resp.json()
            if not body.get("success", False):
                raise RuntimeError(f"CKAN error from {self.base_url}: {body.get('error')}")
            packages = (body.get("result") or {}).get("results") or []
            reached_known = False
            for pkg in packages:
                modified = pkg.get("metadata_modified") or ""
                if newest is None or modified > newest:
                    newest = modified
                if cursor and modified and modified <= cursor:
                    reached_known = True
                    break
                result.records.append(normalize(self.portal, pkg, self.base_url))
            total = int((body.get("result") or {}).get("count") or 0)
            start += len(packages)
            if reached_known or not packages or start >= total:
                complete = True
                break
        # Only move the cursor once we have walked back to known data; a run cut short by
        # max_pages keeps the old cursor so the next run fills the gap (upserts dedupe).
        result.cursor = max(filter(None, [newest, cursor]), default=None) if complete else cursor
        return result
