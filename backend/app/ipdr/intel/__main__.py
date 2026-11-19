r"""Command line for threat-intelligence feeds (SEC-09; importers SEC-24).

    cd backend
    .venv\Scripts\python -m app.intel load-feed ..\data\generated\world-42\ti_indicators.csv --feed synthetic_ti --retrieved-at 2026-03-01T00:00:00Z
    .venv\Scripts\python -m app.intel import-feed torbulkexitlist.txt --format tor_exit_list --feed tor_exits
    .venv\Scripts\python -m app.intel import-feed ipblocklist.csv --format feodo_csv --feed feodo_c2 --source-url https://feodotracker.abuse.ch/downloads/ipblocklist.csv
    .venv\Scripts\python -m app.intel import-feed vpn-ipv4.txt --format ip_list --category vpn --score 40 --feed vpn_ranges
    .venv\Scripts\python -m app.intel feeds

``load-feed`` reads the module's own feed format (docs/DATA_FORMATS.md §6); ``import-feed`` converts a provider file
first (``app.intel.adapters``: tor_exit_list, feodo_csv, threatfox_csv, spamhaus_drop, ip_list; gzip accepted) and
keeps the original file's SHA-256 as the snapshot hash. Loading audits as ``cli:<OS account>`` (README L-21), runs
a retro-hunt over stored flows, and closes the feed's previous snapshot. Newly ingested flows are matched in real
time against active indicators. Nothing is downloaded by the module: files are fetched by the operator (offline
machine, ARCHITECTURE X-04).
"""
from __future__ import annotations

import argparse
import getpass
import sys
from datetime import datetime, timezone
from pathlib import Path

from sqlalchemy import text
from sqlalchemy.exc import OperationalError

from app.ipdr.config import ConfigurationError, Settings, get_settings
from app.ipdr.db import build_engine
from app.ipdr.intel import adapters
from app.ipdr.intel.feeds import FeedError, LoadResult, load_feed, load_feed_data
from app.ipdr.security.audit import Actor


def _common(f: argparse.ArgumentParser) -> None:
    f.add_argument("--retrieved-at", help="when the file was retrieved (ISO-8601 with offset; default now)")
    f.add_argument("--version-label", help="default <retrieved_at>-<sha256 prefix>")
    f.add_argument("--source-url", help="where the file came from (recorded with the snapshot)")
    f.add_argument("--allow-partial", action="store_true", help="load valid rows even if some are invalid")
    f.add_argument("--no-retro", action="store_true", help="skip the retro-hunt over stored flows")


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="python -m app.intel", description="Threat-intelligence feed snapshots")
    sub = p.add_subparsers(dest="cmd", required=True)
    f = sub.add_parser("load-feed", help="load a feed file (module format) as a new versioned snapshot and retro-hunt")
    f.add_argument("file", type=Path)
    f.add_argument("--feed", required=True, help="feed name, e.g. synthetic_ti (^[a-z0-9_]{2,64}$)")
    _common(f)
    i = sub.add_parser("import-feed", help="convert a provider file (Tor, Feodo, ThreatFox, Spamhaus, IP list) and load it")
    i.add_argument("file", type=Path)
    i.add_argument("--format", required=True, choices=adapters.FORMATS)
    i.add_argument("--feed", required=True, help="feed name, e.g. tor_exits, feodo_c2 (^[a-z0-9_]{2,64}$)")
    i.add_argument("--category", help="ip_list only: category of every entry")
    i.add_argument("--score", type=int, help="ip_list only: score 0-100 (default 50)")
    i.add_argument("--confidence", type=int, help="ip_list only: confidence 0-100 (default 70)")
    i.add_argument("--label", help="ip_list only: description stored with each entry (e.g. the provider)")
    _common(i)
    sub.add_parser("feeds", help="list feed snapshots")
    return p


def _report(r: LoadResult) -> None:
    if r.already_loaded:
        print(f"already loaded: feed {r.feed} snapshot {r.snapshot_id} ({r.version_label}), sha256 {r.sha256}")
        return
    print(f"feed {r.feed} snapshot {r.snapshot_id} version {r.version_label}")
    print(f"  sha256 {r.sha256}; indicators {r.indicators}; rejected {len(r.rejected)}; "
          f"previous indicators closed {r.closed_previous}")
    for x in r.rejected[:20]:
        print(f"  rejected line {x['line']}: {x['reason']}")
    if r.retro_matches:
        print(f"  retro-hunt matches: {r.retro_matches}")


def main(argv: list[str] | None = None, settings: Settings | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        settings = settings or get_settings()
    except ConfigurationError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2
    engine = build_engine(settings)
    actor = Actor(None, f"cli:{getpass.getuser()}"[:64])
    try:
        if args.cmd in ("load-feed", "import-feed"):
            at = datetime.fromisoformat(args.retrieved_at.replace("Z", "+00:00")) if args.retrieved_at else None
            common = dict(feed=args.feed, retrieved_at=at, version_label=args.version_label, source_url=args.source_url,
                          allow_partial=args.allow_partial, retro=not args.no_retro, actor=actor)
            if args.cmd == "load-feed":
                _report(load_feed(engine, args.file, **common))
            else:
                conv = adapters.convert(args.file.read_bytes(), args.format, category=args.category, score=args.score,
                                        confidence=args.confidence, label=args.label)
                print(f"{args.format}: {conv.lines} line(s) -> {len(conv.rows)} indicator(s); merged duplicates "
                      f"{conv.merged}; skipped {conv.skipped or 'none'}")
                _report(load_feed_data(engine, conv.feed_bytes(), source_sha256=conv.source_sha256,
                                       source_info=conv.info(), **common))
        elif args.cmd == "feeds":
            with engine.connect() as conn:
                for s in conn.execute(text(
                        "SELECT s.id, s.feed, s.version_label, s.retrieved_at, s.indicator_count, s.sha256, "
                        "(SELECT count(*) FROM ti_indicator i WHERE i.snapshot_id = s.id AND i.valid_to IS NULL) AS active "
                        "FROM ti_feed_snapshot s ORDER BY s.feed, s.retrieved_at")):
                    print(f"{s.id:>4} {s.feed:<20} {s.version_label:<30} "
                          f"{s.retrieved_at.astimezone(timezone.utc):%Y-%m-%d %H:%MZ} "
                          f"indicators {s.indicator_count:>6} active {s.active:>6}  {s.sha256[:16]}…")
    except (FeedError, ValueError, OSError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    except OperationalError:
        print("ERROR: database unavailable", file=sys.stderr)
        return 1
    finally:
        engine.dispose()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
