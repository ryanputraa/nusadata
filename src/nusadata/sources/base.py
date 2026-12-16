"""Source interface shared by every collector."""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any, ClassVar

from ..http import HttpClient


@dataclass
class CollectResult:
    records: list[Mapping[str, Any]] = field(default_factory=list)
    cursor: str | None = None  # new incremental cursor to persist, if any
    pages: int = 0
    skipped_not_modified: int = 0


class Source(ABC):
    """A collector for one public dataset.

    Implementations fetch with the shared :class:`PoliteClient`, normalize each item into
    a flat ``dict`` with a stable ``id`` (and ``occurred_at`` when the data has a time),
    and may return a cursor so the next run only fetches what is new.
    """

    name: ClassVar[str] = ""
    title: ClassVar[str] = ""
    homepage: ClassVar[str] = ""
    attribution: ClassVar[str] = ""
    #: Minimum seconds between requests per host this source talks to.
    host_intervals: ClassVar[dict[str, float]] = {}
    #: When True, a blank field in a new record keeps the stored value (see Store.upsert).
    merge_updates: ClassVar[bool] = False
    #: Option names the constructor understands (see ``get_source``).
    accepts: ClassVar[frozenset[str]] = frozenset()

    def __init__(self, **options: Any) -> None:
        """Options are validated here, so a bad setting fails before any request is made."""
        self.options = options

    @abstractmethod
    def collect(self, client: HttpClient, cursor: str | None = None) -> CollectResult:
        """Fetch and normalize records. ``cursor`` is the value saved by the last run."""
