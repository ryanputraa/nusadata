"""Glue: run a source with a polite client and persist the results."""

from __future__ import annotations

import logging
from dataclasses import dataclass

from .http import PoliteClient
from .sources import Source
from .store import Store, UpsertResult

log = logging.getLogger(__name__)


@dataclass
class RunSummary:
    source: str
    status: str
    result: UpsertResult
    pages: int = 0
    not_modified: int = 0
    cursor: str | None = None
    error: str | None = None

    def line(self) -> str:
        r = self.result
        text = (
            f"{self.source}: {self.status} | {r.inserted} new, {r.updated} changed, "
            f"{r.unchanged} unchanged | {self.pages} request(s), {self.not_modified} not modified"
        )
        if self.error:
            text += f" | error: {self.error}"
        return text


def run_source(source: Source, store: Store, client: PoliteClient) -> RunSummary:
    for host, interval in source.host_intervals.items():
        current = client.rate_limiter.interval_for(host)
        client.rate_limiter.per_host[host] = max(current, interval)

    state_key = _state_key(source)
    run_id = store.start_run(source.name)
    cursor = store.get_cursor(state_key)
    try:
        collected = source.collect(client, cursor=cursor)
        upserted = store.upsert(source.name, collected.records)
        if collected.cursor != cursor:
            store.set_cursor(state_key, collected.cursor)
    except Exception as exc:  # recorded in the runs table, then re-raised to the caller
        store.finish_run(run_id, UpsertResult(), status="error", error=str(exc))
        log.debug("run failed for %s", source.name, exc_info=True)
        return RunSummary(source.name, "error", UpsertResult(), error=str(exc))
    store.finish_run(run_id, upserted)
    return RunSummary(
        source.name,
        "ok",
        upserted,
        pages=collected.pages,
        not_modified=collected.skipped_not_modified,
        cursor=collected.cursor,
    )


def _state_key(source: Source) -> str:
    """Cursor key; CKAN keeps one cursor per portal so portals don't overwrite each other."""
    portal = getattr(source, "portal", None)
    return f"{source.name}:{portal}" if portal else source.name
