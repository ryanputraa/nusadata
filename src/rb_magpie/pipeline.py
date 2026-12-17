"""Glue: run a source with a polite client and persist the results."""

from __future__ import annotations

import logging
from dataclasses import dataclass

from .http import PoliteClient, ValidatorCache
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


class _PendingValidators:
    """Holds the ETags and Last-Modified values seen during one run.

    They are written to the real cache only after the run's records are stored. If they
    were saved straight away, a run that failed halfway would leave validators behind for
    responses whose records never reached the database, and the next run would get a
    304 for them and skip that data for good.
    """

    def __init__(self, backing: ValidatorCache) -> None:
        self.backing = backing
        self.pending: dict[str, tuple[str | None, str | None]] = {}

    def get_validators(self, url: str) -> tuple[str | None, str | None]:
        if url in self.pending:
            return self.pending[url]
        return self.backing.get_validators(url)

    def set_validators(self, url: str, etag: str | None, last_modified: str | None) -> None:
        self.pending[url] = (etag, last_modified)

    def commit(self) -> None:
        for url, (etag, last_modified) in self.pending.items():
            self.backing.set_validators(url, etag, last_modified)
        self.pending.clear()


def run_source(source: Source, store: Store, client: PoliteClient) -> RunSummary:
    """Collect one source and store its records; failures are recorded, not raised."""
    for host, interval in source.host_intervals.items():
        current = client.rate_limiter.interval_for(host)
        client.rate_limiter.per_host[host] = max(current, interval)

    state_key = _state_key(source)
    run_id = store.start_run(source.name)
    cursor = store.get_cursor(state_key)
    backing = client.validator_cache
    pending = _PendingValidators(backing) if backing is not None else None
    client.validator_cache = pending
    try:
        collected = source.collect(client, cursor=cursor)
        upserted = store.upsert(source.name, collected.records, merge=source.merge_updates)
        if collected.cursor != cursor:
            store.set_cursor(state_key, collected.cursor)
        if pending is not None:
            pending.commit()
    except Exception as exc:  # recorded in the runs table and returned in the summary
        store.finish_run(run_id, UpsertResult(), status="error", error=str(exc))
        log.debug("run failed for %s", source.name, exc_info=True)
        return RunSummary(source.name, "error", UpsertResult(), error=str(exc))
    except BaseException:  # Ctrl+C: close the run so status doesn't show it running forever
        store.finish_run(run_id, UpsertResult(), status="error", error="interrupted")
        raise
    finally:
        client.validator_cache = backing
    store.finish_run(
        run_id,
        upserted,
        requests=collected.pages,
        not_modified=collected.skipped_not_modified,
    )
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
