"""An MCP server over nusadata's sources and offline helpers.

Install with ``pip install "nusadata[mcp]"`` and start it with ``nusadata mcp`` or
``nusadata-mcp``. Every tool is read-only. The remote tools reuse the collectors in
:mod:`nusadata.sources` and fetch through :class:`~nusadata.cache.CachingClient`, so
robots.txt, per-host spacing and retry rules are the same as for ``nusadata collect``,
and repeated questions are answered from a short-lived cache.
"""

from __future__ import annotations

import argparse
import logging
import os
import re
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Annotated, Any, Literal, cast

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp_types import ToolAnnotations
from pydantic import Field

from . import __version__, rupiah, tax
from ._typing import TypedDict
from .cache import CachingClient
from .cli import add_server_arguments
from .http import DEFAULT_USER_AGENT, DisallowedByRobots, FetchError, HttpClient, PoliteClient
from .ratelimit import HostRateLimiter
from .sources import REGISTRY
from .sources.bmkg_quakes import BmkgQuakes, QuakeRecord
from .sources.bmkg_weather import ADM4, BmkgWeather, WeatherRecord
from .sources.ckan import PORTALS, CkanCatalog, CkanError, DatasetRecord, parse_portals
from .store import Store, StoreError

log = logging.getLogger(__name__)

INSTRUCTIONS = """\
Indonesian public data, read-only. Earthquake and forecast tools read BMKG's official
feeds; quote the attribution field whenever you pass their results on. Forecasts need a
village (adm4) code such as 31.71.03.1001. Dataset tools search the CKAN open-data
portals listed by list_portals. The money tools work offline: rupiah in words
(terbilang), PPN under the rules in force since 2025, and NPWP format checks.
Times are UTC (occurred_at) with the local Indonesian time and zone (WIB, WITA, WIT)
alongside.
"""

BMKG_ATTRIBUTION = BmkgQuakes.attribution
READ_ONLY_REMOTE = ToolAnnotations(read_only_hint=True, open_world_hint=True, idempotent_hint=True)
READ_ONLY_LOCAL = ToolAnnotations(read_only_hint=True, open_world_hint=False, idempotent_hint=True)
SLOT_HOURS = 3
_TAGS = re.compile(r"<[^>]+>")
_SPACE = re.compile(r"\s+")


class LatestQuake(TypedDict):
    earthquake: QuakeRecord | None
    attribution: str


class QuakeList(TypedDict):
    feed: str
    count: int
    earthquakes: list[QuakeRecord]
    attribution: str


class ForecastSlot(TypedDict):
    occurred_at: str
    local_datetime: str | None
    local_zone: str | None
    weather: str | None
    weather_en: str | None
    weather_code: int | None
    temperature_c: float | None
    humidity_pct: float | None
    cloud_cover_pct: float | None
    precipitation_mm: float | None
    wind_from: str | None
    wind_to: str | None
    wind_speed_kmh: float | None
    visibility: str | None


class Forecast(TypedDict):
    adm4: str
    village: str | None
    district: str | None
    regency: str | None
    province: str | None
    latitude: float | None
    longitude: float | None
    slots: list[ForecastSlot]
    attribution: str


class Portal(TypedDict):
    name: str
    url: str


class DatasetSearch(TypedDict):
    portal: str
    query: str
    total: int
    datasets: list[DatasetRecord]


class Words(TypedDict):
    amount: str
    formatted: str
    words: str


class StoredRecords(TypedDict):
    source: str
    count: int
    records: list[dict[str, Any]]


def default_client(user_agent: str = DEFAULT_USER_AGENT) -> CachingClient:
    """The client the server uses unless given one: polite, cached, and quick to give up.

    Someone is waiting on each answer, so it retries less and waits less for a busy host
    than the collectors do; a host that asks for a long pause is left alone for that long.
    """
    intervals: dict[str, float] = {}
    for cls in REGISTRY.values():
        intervals.update(cls.host_intervals)
    polite = PoliteClient(
        user_agent=user_agent,
        rate_limiter=HostRateLimiter(per_host=intervals),
        max_retries=2,
        max_backoff=8.0,
        max_retry_after=10.0,
        timeout=15.0,
    )
    return CachingClient(polite)


def configured_portals(
    extra: Sequence[str] = (), env: dict[str, str] | None = None
) -> dict[str, str]:
    """Built-in portals, then ``$NUSADATA_CKAN_PORTALS``, then ``--ckan-portal`` values.

    Each extra is ``name=https://host`` (several may be joined with commas). Only these
    portals can be searched: a client cannot point the server at an arbitrary URL.
    """
    env = dict(os.environ) if env is None else env
    portals = dict(PORTALS)
    portals.update(parse_portals(env.get("NUSADATA_CKAN_PORTALS", "")))
    for spec in extra:
        portals.update(parse_portals(spec))
    return portals


def clip(text: str | None, limit: int) -> str:
    """Plain text from CKAN's notes (which often hold HTML), cut to ``limit`` characters."""
    if not text:
        return ""
    plain = _SPACE.sub(" ", _TAGS.sub(" ", text)).strip()
    return plain if len(plain) <= limit else plain[: limit - 1].rstrip() + "…"


def describe(exc: Exception) -> str:
    """A short message for a failed fetch that makes sense to whoever asked."""
    if isinstance(exc, FetchError):
        host = re.sub(r"^https?://([^/]+).*$", r"\1", exc.url)
        if exc.retry_after:
            return f"{host} is limiting requests; try again in about {exc.retry_after:.0f}s."
        if exc.status == 404:
            return f"{host}: not found at the source."
        if exc.status == 429:
            return f"{host} is limiting requests; try again in a minute."
        if exc.status is None:
            return f"could not reach {host} ({exc.reason}); try again later."
        return f"{host} answered HTTP {exc.status}; try again later."
    return str(exc)


@contextmanager
def _remote() -> Iterator[None]:
    """Turn a failed fetch into a tool error the client can show."""
    try:
        yield
    except (FetchError, DisallowedByRobots, CkanError) as exc:
        raise ToolError(describe(exc)) from exc


def forecast_slots(records: list[WeatherRecord], now: datetime, hours: int) -> list[ForecastSlot]:
    """Slots from the one running at ``now`` onwards, covering about ``hours`` hours."""
    start = now.astimezone(UTC) - timedelta(hours=SLOT_HOURS)
    upcoming = [
        r for r in records if datetime.fromisoformat(r["occurred_at"]).astimezone(UTC) > start
    ]
    upcoming.sort(key=lambda r: r["occurred_at"])
    keys = ForecastSlot.__annotations__
    return [
        cast(ForecastSlot, {k: r[k] for k in keys})  # type: ignore[literal-required]
        for r in upcoming[: max(1, hours // SLOT_HOURS)]
    ]


def build_server(
    client: HttpClient | None = None,
    *,
    now: Callable[[], datetime] | None = None,
    portals: dict[str, str] | None = None,
    db: str | Path | None = None,
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"] = "WARNING",
) -> MCPServer:
    """Build the server. ``db`` adds a ``collected_records`` tool over that SQLite file."""
    http: HttpClient = client if client is not None else default_client()
    clock = now or (lambda: datetime.now(UTC))
    known_portals = dict(PORTALS) if portals is None else dict(portals)
    server = MCPServer(
        name="nusadata",
        title="Indonesian public data",
        instructions=INSTRUCTIONS,
        version=__version__,
        website_url="https://github.com/ryanputraa/nusadata",
        log_level=log_level,
    )

    # Earthquakes -------------------------------------------------------------------

    def quakes(feed: str) -> list[QuakeRecord]:
        with _remote():
            records = BmkgQuakes(feeds=[feed]).collect(http).records
        return [cast(QuakeRecord, r) for r in records]

    @server.tool(title="Latest earthquake in Indonesia", annotations=READ_ONLY_REMOTE)
    def latest_earthquake() -> LatestQuake:
        """The most recent earthquake BMKG has published (gempa terbaru): time, magnitude,
        depth, location, tsunami potential, where it was felt and a shakemap link."""
        found = quakes("latest")
        return {"earthquake": found[0] if found else None, "attribution": BMKG_ATTRIBUTION}

    @server.tool(title="Recent earthquakes in Indonesia", annotations=READ_ONLY_REMOTE)
    def recent_earthquakes(
        feed: Annotated[
            Literal["recent_m5", "felt"],
            Field(
                description="'recent_m5': the last 15 quakes of magnitude 5.0 or more. "
                "'felt': the last 15 quakes people reported feeling (gempa dirasakan)."
            ),
        ] = "recent_m5",
        min_magnitude: Annotated[
            float, Field(ge=0, le=10, description="Leave out quakes smaller than this.")
        ] = 0,
        region_contains: Annotated[
            str | None,
            Field(
                description="Keep only quakes whose region, or a place where they were felt, "
                "contains this text, e.g. 'Sulawesi' or 'Bantul'."
            ),
        ] = None,
    ) -> QuakeList:
        """Recent earthquakes from BMKG, newest first."""
        found = [q for q in quakes(feed) if (q["magnitude"] or 0) >= min_magnitude]
        if region_contains and region_contains.strip():
            needle = region_contains.strip().lower()
            found = [
                q
                for q in found
                if needle in q["region"].lower()
                or any(needle in f["places"].lower() for f in q["felt"])
            ]
        return {
            "feed": feed,
            "count": len(found),
            "earthquakes": found,
            "attribution": BMKG_ATTRIBUTION,
        }

    # Weather -----------------------------------------------------------------------

    @server.tool(title="Weather forecast for an Indonesian village", annotations=READ_ONLY_REMOTE)
    def weather_forecast(
        adm4: Annotated[
            str,
            Field(
                description="Kemendagri village code (kode wilayah adm4), e.g. 31.71.03.1001 "
                "for Gunung Sahari Selatan, Jakarta."
            ),
        ],
        hours: Annotated[
            int, Field(ge=3, le=72, description="How far ahead to return, in hours.")
        ] = 24,
    ) -> Forecast:
        """BMKG's forecast in 3-hour steps, starting with the step running now: weather,
        temperature, humidity, cloud cover, rain, wind and visibility."""
        code = adm4.strip()
        if not ADM4.match(code):
            raise ToolError("adm4 must look like NN.NN.NN.NNNN, for example 31.71.03.1001.")
        with _remote():
            records = cast(list[WeatherRecord], BmkgWeather(adm4=code).collect(http).records)
        slots = forecast_slots(records, clock(), hours)
        if not records or not slots:
            raise ToolError(
                f"BMKG has no current forecast for {code}. Check that the code is a village "
                "(desa/kelurahan), not a district or regency."
            )
        place = records[0]
        return {
            "adm4": place["adm4"],
            "village": place["village"],
            "district": place["district"],
            "regency": place["regency"],
            "province": place["province"],
            "latitude": place["latitude"],
            "longitude": place["longitude"],
            "slots": slots,
            "attribution": BMKG_ATTRIBUTION,
        }

    # Open data ---------------------------------------------------------------------

    def catalog(portal: str) -> CkanCatalog:
        name = portal.strip().lower()
        base_url = known_portals.get(name)
        if not base_url:
            raise ToolError(
                f"Unknown portal {portal!r}. Available: {', '.join(sorted(known_portals))}."
            )
        return CkanCatalog(portal=name, base_url=base_url)

    @server.tool(title="List open-data portals", annotations=READ_ONLY_LOCAL)
    def list_portals() -> list[Portal]:
        """The CKAN open-data portals this server can search."""
        return [{"name": n, "url": u} for n, u in sorted(known_portals.items())]

    @server.tool(title="Search an open-data portal", annotations=READ_ONLY_REMOTE)
    def search_datasets(
        portal: Annotated[str, Field(description="Portal name from list_portals, e.g. 'kaltim'.")],
        query: Annotated[
            str,
            Field(
                description="Words to search for; Indonesian works best "
                "(e.g. 'jumlah penduduk', 'banjir')."
            ),
        ],
        rows: Annotated[int, Field(ge=1, le=25, description="How many datasets to return.")] = 10,
    ) -> DatasetSearch:
        """Find datasets on a government open-data portal, with their downloadable files.
        Descriptions are shortened; use get_dataset for the full text."""
        source = catalog(portal)
        with _remote():
            total, datasets = source.search(http, query, rows=rows)
        for d in datasets:
            d["description"] = clip(d["description"], 240)
        return {"portal": source.portal, "query": query, "total": total, "datasets": datasets}

    @server.tool(title="Get one dataset", annotations=READ_ONLY_REMOTE)
    def get_dataset(
        portal: Annotated[str, Field(description="Portal name from list_portals.")],
        dataset: Annotated[
            str, Field(description="The dataset's name or id from search_datasets.")
        ],
    ) -> DatasetRecord:
        """One dataset in full: description, licence, tags and every file with its format
        and URL."""
        source = catalog(portal)
        with _remote():
            record = source.show(http, dataset.strip())
        record["description"] = clip(record["description"], 4000)
        return record

    # Money -------------------------------------------------------------------------

    @server.tool(title="Rupiah in words (terbilang)", annotations=READ_ONLY_LOCAL)
    def rupiah_in_words(
        amount: Annotated[
            str | int | float,
            Field(description="Amount in rupiah, e.g. 1250000 or '1250000.50'."),
        ],
    ) -> Words:
        """Write an amount the way it goes on an Indonesian invoice or receipt: 1250000
        becomes 'satu juta dua ratus lima puluh ribu rupiah'."""
        try:
            value = rupiah.to_decimal(amount)
            return {
                "amount": str(value),
                "formatted": rupiah.format_rupiah(value),
                "words": rupiah.terbilang_rupiah(value),
            }
        except (ValueError, ArithmeticError) as exc:
            raise ToolError(f"Can't read {amount!r} as an amount: {exc}") from exc

    @server.tool(title="Calculate PPN (Indonesian VAT)", annotations=READ_ONLY_LOCAL)
    def calculate_ppn(
        amount: Annotated[str | int | float, Field(description="Amount in rupiah.")],
        mode: Annotated[
            tax.TaxMode,
            Field(
                description="'ppn': most goods and services, 12% of a tax base of 11/12 of "
                "the price (11% effective). 'ppn_full': goods subject to PPnBM (luxury "
                "goods), 12% of the full price. 'none': no PPN."
            ),
        ] = "ppn",
        amount_includes_tax: Annotated[
            bool,
            Field(description="True when amount is a final price that already includes PPN."),
        ] = False,
    ) -> tax.PpnResult:
        """PPN under the rules in force since 1 January 2025, with the total in words."""
        try:
            return tax.calculate_ppn(amount, mode, includes_tax=amount_includes_tax)
        except (ValueError, ArithmeticError) as exc:
            raise ToolError(str(exc)) from exc

    @server.tool(title="Check an NPWP", annotations=READ_ONLY_LOCAL)
    def check_npwp(
        npwp: Annotated[
            str,
            Field(description="NPWP, NIK used as NPWP, or NITKU; dots and dashes are fine."),
        ],
    ) -> tax.NpwpResult:
        """Check an Indonesian tax number's format and convert between the 15-digit and
        16-digit forms. Format only: it cannot tell whether DJP has registered it."""
        return tax.check_npwp(npwp)

    # Local data --------------------------------------------------------------------

    if db is not None:
        db_path = Path(db).expanduser().resolve()

        @server.tool(title="Records collected by nusadata", annotations=READ_ONLY_LOCAL)
        def collected_records(
            source: Annotated[
                Literal["bmkg-quakes", "bmkg-weather", "ckan"],
                Field(description="Which collector's records to read."),
            ],
            since: Annotated[
                str | None,
                Field(description="Only records at or after this date or ISO time (UTC)."),
            ] = None,
            limit: Annotated[int, Field(ge=1, le=100, description="Newest N records.")] = 20,
        ) -> StoredRecords:
            """Records that `nusadata collect` or `nusadata watch` stored in the local
            database, newest first. Useful for history beyond what the live feeds keep."""
            try:
                with Store(db_path, readonly=True) as store:
                    records = list(store.iter_records(source, since=since, limit=limit))
            except StoreError as exc:
                raise ToolError(f"{exc}. Run `nusadata collect {source}` first.") from exc
            except ValueError as exc:
                raise ToolError(str(exc)) from exc
            return {"source": source, "count": len(records), "records": records}

    # Prompt ------------------------------------------------------------------------

    @server.prompt(title="Earthquake briefing")
    def earthquake_briefing(area: str = "Indonesia") -> str:
        """A short briefing on recent earthquakes near an area."""
        return (
            "Using latest_earthquake and recent_earthquakes (both the 'recent_m5' and the "
            f"'felt' feeds), give a short briefing on earthquakes affecting {area} in the "
            "past few days: when, how strong, how deep, where they were felt and whether "
            "BMKG reported any tsunami potential. Give local times with their zone (WIB, "
            "WITA or WIT). End with BMKG's attribution line."
        )

    return server


def serve(args: argparse.Namespace) -> int:
    """Run the server until the client disconnects (stdio) or it is interrupted (HTTP)."""
    for spec in args.ckan_portal:
        if not parse_portals(spec):
            raise ValueError(f"--ckan-portal expects name=https://host, got {spec!r}")
    server = build_server(
        default_client(args.user_agent),
        portals=configured_portals(args.ckan_portal),
        db=args.db,
        log_level="DEBUG" if args.verbose else "WARNING",
    )
    if args.transport == "stdio":
        server.run("stdio")
    else:
        server.run("streamable-http", host=args.host, port=args.port)
    return 0


def main(argv: list[str] | None = None) -> int:
    """``nusadata-mcp``: the same as ``nusadata mcp``."""
    parser = argparse.ArgumentParser(
        prog="nusadata-mcp", description="MCP server for Indonesian public data."
    )
    parser.add_argument("--version", action="version", version=f"nusadata-mcp {__version__}")
    parser.add_argument(
        "--db",
        default=os.environ.get("NUSADATA_DB", "nusadata.db"),
        help="SQLite file the collected_records tool reads (default: $NUSADATA_DB or nusadata.db)",
    )
    parser.add_argument("-v", "--verbose", action="store_true", help="log HTTP activity")
    add_server_arguments(parser)
    args = parser.parse_args(argv)
    logging.basicConfig(  # stderr: on stdio, stdout belongs to the protocol
        level=logging.DEBUG if args.verbose else logging.WARNING,
        format="%(levelname)s %(name)s: %(message)s",
    )
    try:
        return serve(args)
    except ValueError as exc:
        parser.error(str(exc))
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
