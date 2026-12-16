"""Command-line interface: ``nusadata collect|watch|export|status|sources``."""

from __future__ import annotations

import argparse
import contextlib
import logging
import random
import re
import sys
import time
from collections.abc import Iterator
from typing import Any, TextIO

from . import __version__
from .export import write_csv, write_jsonl
from .http import DEFAULT_USER_AGENT, PoliteClient
from .pipeline import run_source
from .ratelimit import HostRateLimiter
from .sources import REGISTRY, get_source
from .store import Store

_DURATION = re.compile(r"^(\d+(?:\.\d+)?)([smh]?)$")


def parse_duration(text: str) -> float:
    """``"90"`` -> 90s, ``"5m"`` -> 300s, ``"1h"`` -> 3600s."""
    match = _DURATION.match(text.strip().lower())
    if not match:
        raise argparse.ArgumentTypeError(f"invalid duration {text!r}; try 30s, 5m or 1h")
    value, unit = float(match.group(1)), match.group(2) or "s"
    return value * {"s": 1, "m": 60, "h": 3600}[unit]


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
    print(f"watching {source.name} every {args.every:.0f}s (Ctrl+C to stop)")
    runs = 0
    try:
        with Store(args.db) as store, _client(args, store) as client:
            while args.times == 0 or runs < args.times:
                summary = run_source(source, store, client)
                runs += 1
                print(time.strftime("%Y-%m-%d %H:%M:%S"), summary.line(), flush=True)
                if args.times and runs >= args.times:
                    break
                # jitter so many installs don't hit the server on the same second
                time.sleep(args.every * random.uniform(0.9, 1.1))
    except KeyboardInterrupt:
        print("\nstopped")
    return 0


@contextlib.contextmanager
def _output(path: str | None) -> Iterator[TextIO]:
    if not path:
        yield sys.stdout
        return
    with open(path, "w", encoding="utf-8", newline="") as handle:
        yield handle


def cmd_export(args: argparse.Namespace) -> int:
    with Store(args.db) as store:
        records = store.iter_records(args.source, since=args.since, limit=args.limit)
        with _output(args.output) as out:
            writer = write_csv if args.format == "csv" else write_jsonl
            count = writer(records, out)
    print(f"exported {count} record(s)", file=sys.stderr)
    return 0


def cmd_status(args: argparse.Namespace) -> int:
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
                f"+{run['inserted']} ~{run['updated']} ={run['unchanged']}  {run['started_at']}"
                + (f"  {run['error']}" if run["error"] else "")
            )
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="nusadata", description="Polite, incremental collectors for Indonesian open data."
    )
    parser.add_argument("--version", action="version", version=f"nusadata {__version__}")
    parser.add_argument("-v", "--verbose", action="store_true", help="log HTTP activity")
    parser.add_argument("--db", default="nusadata.db", help="SQLite file (default: nusadata.db)")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("sources", help="list available sources").set_defaults(func=cmd_sources)

    def add_collect_args(p: argparse.ArgumentParser) -> None:
        p.add_argument("source", choices=sorted(REGISTRY))
        p.add_argument("--feed", action="append", help="bmkg-quakes: latest, recent_m5, felt")
        p.add_argument("--adm4", action="append", help="bmkg-weather: village code (repeatable)")
        p.add_argument("--portal", help="ckan: preset portal (kaltim, aceh, bnpb)")
        p.add_argument("--base-url", help="ckan: any CKAN portal base URL")
        p.add_argument("--query", help="ckan: Solr query (default *:*)")
        p.add_argument("--rows", type=int, help="ckan: page size (default 100)")
        p.add_argument("--max-pages", type=int, help="ckan: page cap per run (default 50)")
        p.add_argument("--user-agent", default=DEFAULT_USER_AGENT)
        p.add_argument(
            "--min-interval", type=float, default=1.0, help="seconds between requests per host"
        )

    collect = sub.add_parser("collect", help="fetch once and store")
    add_collect_args(collect)
    collect.set_defaults(func=cmd_collect)

    watch = sub.add_parser("watch", help="collect on a schedule")
    add_collect_args(watch)
    watch.add_argument("--every", type=parse_duration, default=parse_duration("5m"))
    watch.add_argument("--times", type=int, default=0, help="stop after N runs (0 = forever)")
    watch.set_defaults(func=cmd_watch)

    export = sub.add_parser("export", help="write stored records as CSV or JSON Lines")
    export.add_argument("source", choices=sorted(REGISTRY))
    export.add_argument("--format", choices=["csv", "jsonl"], default="csv")
    export.add_argument("--since", help="only records at or after this ISO time")
    export.add_argument("--limit", type=int)
    export.add_argument("-o", "--output", help="file to write (default: stdout)")
    export.set_defaults(func=cmd_export)

    status = sub.add_parser("status", help="record counts and recent runs")
    status.add_argument("--runs", type=int, default=10)
    status.set_defaults(func=cmd_status)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.WARNING,
        format="%(levelname)s %(name)s: %(message)s",
    )
    try:
        return int(args.func(args))
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
