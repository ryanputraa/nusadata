"""Command-line interface.

Collectors: ``sources``, ``collect``, ``watch``, ``export``, ``status``.
Offline helpers: ``terbilang``, ``ppn``, ``npwp``. MCP server: ``mcp``.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import logging
import os
import random
import re
import sys
import time
from collections.abc import Callable, Iterator
from typing import Any, TextIO

from . import __version__, rupiah, tax
from .export import FORMATS, WRITERS
from .http import DEFAULT_USER_AGENT, PoliteClient
from .pipeline import run_source
from .ratelimit import HostRateLimiter
from .sources import REGISTRY, get_source
from .sources.bmkg_quakes import FEEDS
from .sources.ckan import PORTALS
from .store import Store, StoreError, time_bound

_DURATION = re.compile(r"^(\d+(?:\.\d+)?)([smh]?)$")
#: The shortest interval ``watch`` accepts. The feeds it polls change a few times an hour
#: at most, so anything faster only adds load on the publisher.
MIN_WATCH_INTERVAL = 60.0


def parse_duration(text: str) -> float:
    """``"90"`` -> 90s, ``"5m"`` -> 300s, ``"1h"`` -> 3600s."""
    match = _DURATION.match(text.strip().lower())
    if not match:
        raise argparse.ArgumentTypeError(f"invalid duration {text!r}; try 30s, 5m or 1h")
    value, unit = float(match.group(1)), match.group(2) or "s"
    return value * {"s": 1, "m": 60, "h": 3600}[unit]


def _watch_interval(text: str) -> float:
    seconds = parse_duration(text)
    if seconds < MIN_WATCH_INTERVAL:
        raise argparse.ArgumentTypeError(
            f"must be at least {MIN_WATCH_INTERVAL:.0f}s to keep the load on publishers low"
        )
    return seconds


def _int_at_least(minimum: int) -> Callable[[str], int]:
    def parse(text: str) -> int:
        try:
            value = int(text)
        except ValueError:
            raise argparse.ArgumentTypeError(f"expected a whole number, got {text!r}") from None
        if value < minimum:
            raise argparse.ArgumentTypeError(f"expected {minimum} or more, got {value}")
        return value

    return parse


def _non_negative_float(text: str) -> float:
    try:
        value = float(text)
    except ValueError:
        raise argparse.ArgumentTypeError(f"expected a number of seconds, got {text!r}") from None
    if not value >= 0:  # also rejects NaN
        raise argparse.ArgumentTypeError(f"expected 0 or more, got {text!r}")
    return value


def _time(text: str) -> str:
    try:
        time_bound(text)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(str(exc)) from None
    return text


def _source_options(args: argparse.Namespace) -> dict[str, Any]:
    return {
        "feeds": args.feed,
        "adm4": args.adm4,
        "portal": args.portal,
        "base_url": args.base_url,
        "query": args.query,
        "rows": args.rows,
        "max_pages": args.max_pages,
    }


def _client(args: argparse.Namespace, store: Store) -> PoliteClient:
    return PoliteClient(
        user_agent=args.user_agent,
        rate_limiter=HostRateLimiter(default_interval=args.min_interval),
        validator_cache=store,
    )


def cmd_sources(_: argparse.Namespace) -> int:
    for name, cls in REGISTRY.items():
        print(f"{name:14} {cls.title}")
        print(f"{'':14} {cls.homepage}")
        if cls.attribution:
            print(f"{'':14} {cls.attribution}")
    return 0


def cmd_collect(args: argparse.Namespace) -> int:
    source = get_source(args.source, **_source_options(args))
    with Store(args.db) as store, _client(args, store) as client:
        summary = run_source(source, store, client)
    print(summary.line())
    if source.attribution:
        print(source.attribution)
    return 0 if summary.status == "ok" else 1


def cmd_watch(args: argparse.Namespace) -> int:
    source = get_source(args.source, **_source_options(args))
    print(f"watching {source.name} every {args.every:.0f}s (Ctrl+C to stop)", flush=True)
    runs = 0
    status = "ok"
    try:
        with Store(args.db) as store, _client(args, store) as client:
            while args.times == 0 or runs < args.times:
                summary = run_source(source, store, client)
                status = summary.status
                runs += 1
                print(time.strftime("%Y-%m-%d %H:%M:%S"), summary.line(), flush=True)
                if args.times and runs >= args.times:
                    break
                # jitter so many installs don't hit the server on the same second
                time.sleep(args.every * random.uniform(0.9, 1.1))
    except KeyboardInterrupt:
        print("\nstopped")
    return 0 if status == "ok" else 1


@contextlib.contextmanager
def _output(path: str | None) -> Iterator[TextIO]:
    if not path or path == "-":
        yield sys.stdout
        return
    with open(path, "w", encoding="utf-8", newline="") as handle:
        yield handle


def cmd_export(args: argparse.Namespace) -> int:
    with Store(args.db, readonly=True) as store:
        records = store.iter_records(
            args.source, since=args.since, until=args.until, limit=args.limit
        )
        with _output(args.output) as out:
            count = WRITERS[args.format](records, out)
    print(f"exported {count} record(s)", file=sys.stderr)
    return 0


def cmd_status(args: argparse.Namespace) -> int:
    if not os.path.exists(args.db):
        print(f"no database at {args.db} yet; run `nusadata collect bmkg-quakes` to start")
        return 0
    with Store(args.db) as store:
        rows = store.sources()
        runs = store.recent_runs(args.runs)
        if not rows and not runs:
            print("no data yet; run `nusadata collect bmkg-quakes` to start")
            return 0
        print(f"{'source':16}{'records':>9}  last seen")
        for name, count, last in rows:
            print(f"{name:16}{count:>9}  {last}")
        print("\nrecent runs:")
        for run in runs:
            print(
                f"  #{run['id']:<4} {run['source']:14} {run['status']:6} "
                f"+{run['inserted']} ~{run['updated']} ={run['unchanged']}  "
                f"{run['requests']} req, {run['not_modified']} not modified  {run['started_at']}"
                + (f"  {run['error']}" if run["error"] else "")
            )
    return 0


def cmd_terbilang(args: argparse.Namespace) -> int:
    words = rupiah.terbilang_rupiah(args.number) if args.rupiah else rupiah.terbilang(args.number)
    print(words)
    return 0


def cmd_ppn(args: argparse.Namespace) -> int:
    result = tax.calculate_ppn(args.amount, args.mode, includes_tax=args.includes_tax)
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    print(f"{'price':9} {rupiah.format_rupiah(result['price'])}")
    print(f"{'tax base':9} {rupiah.format_rupiah(result['tax_base'])}")
    print(f"{'PPN':9} {rupiah.format_rupiah(result['ppn'])}")
    print(f"{'total':9} {result['total_formatted']}")
    print(f"{'':9} {result['total_in_words']}")
    print(f"\n{result['tax_base_rule']}")
    if result["note"]:
        print(f"note: {result['note']}")
    return 0


def cmd_npwp(args: argparse.Namespace) -> int:
    result = tax.check_npwp(args.number)
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        print(
            ("valid format" if result["valid_format"] else "invalid format")
            + (f" ({result['kind']})" if result["kind"] else "")
        )
        fields = {
            "npwp16": result["npwp16"],
            "npwp15_formatted": result["npwp15_formatted"],
            "branch_code": result["branch_code"],
        }
        for key, field in fields.items():
            if field:
                print(f"{key:17} {field}")
        print(result["explanation"])
    return 0 if result["valid_format"] else 1


def add_server_arguments(parser: argparse.ArgumentParser) -> None:
    """Options shared by ``nusadata mcp`` and ``nusadata-mcp``."""
    parser.add_argument(
        "--transport",
        choices=["stdio", "streamable-http"],
        default="stdio",
        help="stdio (default) for clients that start the server; streamable-http to serve "
        "over HTTP",
    )
    parser.add_argument("--host", default="127.0.0.1", help="HTTP bind address")
    parser.add_argument("--port", type=int, default=8000, help="HTTP port (default 8000)")
    parser.add_argument(
        "--ckan-portal",
        action="append",
        default=[],
        metavar="NAME=URL",
        help="add a CKAN portal clients may search, e.g. jabar=https://opendata.jabarprov.go.id "
        "(repeatable; also $NUSADATA_CKAN_PORTALS)",
    )
    parser.add_argument(
        "--user-agent", default=DEFAULT_USER_AGENT, help="identify yourself to publishers"
    )


def cmd_mcp(args: argparse.Namespace) -> int:
    try:
        from . import mcp_server
    except ImportError as exc:
        if (exc.name or "").partition(".")[0] not in {"mcp", "mcp_types", "pydantic"}:
            raise
        print(
            'error: the MCP server needs the optional dependencies: pip install "nusadata[mcp]"',
            file=sys.stderr,
        )
        return 1
    return mcp_server.serve(args)


def _common(parser: argparse.ArgumentParser, *, top_level: bool) -> None:
    """--db and -v, accepted both before and after the subcommand.

    On subcommands the defaults are suppressed so a value given before the subcommand
    is not overwritten by the subcommand's default.
    """
    db_default = os.environ.get("NUSADATA_DB", "nusadata.db")
    parser.add_argument(
        "--db",
        default=db_default if top_level else argparse.SUPPRESS,
        help="SQLite file (default: $NUSADATA_DB or nusadata.db)",
    )
    parser.add_argument(
        "-v",
        "--verbose",
        action="store_true",
        default=False if top_level else argparse.SUPPRESS,
        help="log HTTP activity",
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="nusadata", description="Polite, incremental collectors for Indonesian open data."
    )
    parser.add_argument("--version", action="version", version=f"nusadata {__version__}")
    _common(parser, top_level=True)
    sub = parser.add_subparsers(dest="command", required=True, metavar="command")

    def add(
        name: str, help_text: str, func: Callable[[argparse.Namespace], int]
    ) -> argparse.ArgumentParser:
        p = sub.add_parser(name, help=help_text, description=help_text)
        _common(p, top_level=False)
        p.set_defaults(func=func)
        return p

    add("sources", "list available sources", cmd_sources)

    def add_collect_args(p: argparse.ArgumentParser) -> None:
        p.add_argument("source", choices=sorted(REGISTRY))
        p.add_argument(
            "--feed", action="append", choices=list(FEEDS), help="bmkg-quakes: feed (repeatable)"
        )
        p.add_argument("--adm4", action="append", help="bmkg-weather: village code (repeatable)")
        p.add_argument("--portal", help=f"ckan: preset portal ({', '.join(PORTALS)})")
        p.add_argument("--base-url", help="ckan: any CKAN portal base URL")
        p.add_argument("--query", help="ckan: Solr query (default *:*)")
        p.add_argument("--rows", type=_int_at_least(1), help="ckan: page size (default 100)")
        p.add_argument(
            "--max-pages", type=_int_at_least(1), help="ckan: page cap per run (default 50)"
        )
        p.add_argument(
            "--user-agent", default=DEFAULT_USER_AGENT, help="identify yourself to publishers"
        )
        p.add_argument(
            "--min-interval",
            type=_non_negative_float,
            default=1.0,
            help="seconds between requests per host (default 1; sources may ask for more)",
        )

    add_collect_args(add("collect", "fetch once and store", cmd_collect))

    watch = add("watch", "collect on a schedule", cmd_watch)
    add_collect_args(watch)
    watch.add_argument(
        "--every",
        type=_watch_interval,
        default=parse_duration("5m"),
        help="time between runs, e.g. 90s, 5m, 1h (default 5m, minimum 60s)",
    )
    watch.add_argument(
        "--times", type=_int_at_least(0), default=0, help="stop after N runs (0 = forever)"
    )

    export = add("export", "write stored records as CSV, JSON Lines or GeoJSON", cmd_export)
    export.add_argument("source", choices=sorted(REGISTRY))
    export.add_argument("--format", choices=FORMATS, default="csv")
    export.add_argument(
        "--since", type=_time, help="records at or after this date or ISO time (UTC if no offset)"
    )
    export.add_argument("--until", type=_time, help="records before this date or ISO time")
    export.add_argument("--limit", type=_int_at_least(1), help="newest N records only")
    export.add_argument("-o", "--output", help="file to write (default: stdout)")

    status = add("status", "record counts and recent runs", cmd_status)
    status.add_argument("--runs", type=_int_at_least(1), default=10)

    words = add("terbilang", "write a number in Indonesian words", cmd_terbilang)
    words.add_argument("number", help="e.g. 1250000 or 3.14")
    words.add_argument("--rupiah", action="store_true", help="as a rupiah amount, with sen")

    ppn = add("ppn", "PPN (VAT) on a price under the rules in force since 2025", cmd_ppn)
    ppn.add_argument("amount", help="amount in rupiah, e.g. 1000000")
    ppn.add_argument(
        "--mode",
        choices=["ppn", "ppn_full", "none"],
        default="ppn",
        help="ppn: 12%% of 11/12 of the price (most goods); ppn_full: 12%% of the full "
        "price (PPnBM goods); none",
    )
    ppn.add_argument("--includes-tax", action="store_true", help="the amount already includes PPN")
    ppn.add_argument("--json", action="store_true", help="print the result as JSON")

    npwp = add("npwp", "check an NPWP, NIK-as-NPWP or NITKU (format only)", cmd_npwp)
    npwp.add_argument("number")
    npwp.add_argument("--json", action="store_true", help="print the result as JSON")

    server = add(
        "mcp",
        'run the MCP server (needs pip install "nusadata[mcp]")',
        cmd_mcp,
    )
    server.epilog = (
        "Speaks MCP over stdio by default, for clients that start the server themselves. "
        "The collected_records tool reads the database given by --db."
    )
    add_server_arguments(server)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.WARNING,
        format="%(levelname)s %(name)s: %(message)s",
    )
    try:
        return int(args.func(args))
    except ValueError as exc:  # bad options, caught before anything is fetched
        print(f"error: {exc}", file=sys.stderr)
        return 2
    except BrokenPipeError:
        # The reader went away (e.g. `nusadata export ... | head`). Point stdout at devnull
        # so the interpreter's final flush doesn't raise again, and exit quietly.
        with contextlib.suppress(OSError, ValueError):
            devnull = os.open(os.devnull, os.O_WRONLY)
            os.dup2(devnull, sys.stdout.fileno())
        return 141
    except (StoreError, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("\ninterrupted", file=sys.stderr)
        return 130
