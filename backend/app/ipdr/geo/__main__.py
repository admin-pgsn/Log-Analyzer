"""Command line for GeoIP / ASN datasets (SEC-10).

    cd backend
    .venv\\Scripts\\python -m app.geo load ..\\data\\generated\\geoip-synth\\geoip_city.csv --source synthetic_city
    .venv\\Scripts\\python -m app.geo load ..\\data\\generated\\geoip-synth\\geoip_asn.csv --source synthetic_asn
    .venv\\Scripts\\python -m app.geo versions
    .venv\\Scripts\\python -m app.geo activate <version_id>
    .venv\\Scripts\\python -m app.geo lookup 198.51.100.23

The source name ends with ``_city`` or ``_asn``; a real DB-IP Lite download uses the same layout and may stay
gzip-compressed, e.g. ``load dbip-city-lite-2026-11.csv.gz --source dbip_lite_city``. MaxMind GeoLite2 CSV files
(SEC-24): ``import-geolite2 --kind city --blocks GeoLite2-City-Blocks-IPv4.csv --blocks GeoLite2-City-Blocks-IPv6.csv
--locations GeoLite2-City-Locations-en.csv --source geolite2_city`` (``--kind asn`` with the ASN blocks files). Loads and activations are audited as ``cli:<OS account>``.
"""
from __future__ import annotations

import argparse
import getpass
import sys
from pathlib import Path

from sqlalchemy import text
from sqlalchemy.exc import OperationalError

from app.ipdr.analytics.geo import lookup
from app.ipdr.analytics.search import SearchError
from app.ipdr.config import ConfigurationError, Settings, get_settings
from app.ipdr.db import build_engine
from app.ipdr.geo import geolite2
from app.ipdr.geo.loader import GeoLoadError, GeoLoadResult, activate_version, load_geoip, load_geoip_data
from app.ipdr.security.audit import Actor


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="python -m app.geo", description="GeoIP / ASN dataset versions")
    sub = p.add_subparsers(dest="cmd", required=True)
    ld = sub.add_parser("load", help="load a DB-IP Lite layout CSV as a new version")
    ld.add_argument("file", type=Path)
    ld.add_argument("--source", required=True, help="e.g. synthetic_city, synthetic_asn, dbip_lite_city")
    ld.add_argument("--version-label", help="default: first 12 hex digits of the SHA-256")
    ld.add_argument("--no-activate", action="store_true", help="load without making it the active version")
    g = sub.add_parser("import-geolite2", help="convert MaxMind GeoLite2 CSV files and load them as a new version")
    g.add_argument("--kind", required=True, choices=["city", "asn"])
    g.add_argument("--blocks", type=Path, action="append", required=True, help="blocks file (repeat for IPv4 and IPv6)")
    g.add_argument("--locations", type=Path, help="city only: GeoLite2-City-Locations-en.csv")
    g.add_argument("--source", required=True, help="e.g. geolite2_city, geolite2_asn")
    g.add_argument("--version-label")
    g.add_argument("--no-activate", action="store_true")
    sub.add_parser("versions", help="list dataset versions")
    a = sub.add_parser("activate", help="make a version the active one of its kind")
    a.add_argument("version_id", type=int)
    lk = sub.add_parser("lookup", help="look up one IP in the active datasets")
    lk.add_argument("ip")
    return p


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
        if args.cmd in ("load", "import-geolite2"):
            if args.cmd == "load":
                r = load_geoip(engine, args.file, source=args.source, version_label=args.version_label,
                               activate=not args.no_activate, actor=actor)
            else:
                if args.kind == "city" and args.locations is None:
                    raise GeoLoadError("--kind city needs --locations GeoLite2-City-Locations-en.csv")
                conv = (geolite2.convert_city(args.blocks, args.locations) if args.kind == "city"
                        else geolite2.convert_asn(args.blocks))
                print(f"GeoLite2 {conv.kind}: {conv.networks} network(s) from {len(conv.files)} file(s)")
                r = load_geoip_data(engine, conv.data, source=args.source, version_label=args.version_label,
                                    activate=not args.no_activate, actor=actor, digest=conv.digest,
                                    source_info={"format": f"geolite2_{conv.kind}", "files": conv.files})
            if r.already_loaded:
                print(f"already loaded: {r.source} version {r.version_id} ({r.version_label}), sha256 {r.sha256}")
                return 0
            print(f"{r.source} ({r.kind}) version {r.version_id} label {r.version_label}")
            print(f"  sha256 {r.sha256}; ranges {r.ranges}; CIDR networks {r.networks}; "
                  f"active {r.active}; deactivated {r.deactivated or []}")
        elif args.cmd == "versions":
            with engine.connect() as conn:
                for v in conn.execute(text("SELECT id, source, version_label, record_count, is_active, sha256 "
                                           "FROM geoip_version ORDER BY source, id")):
                    print(f"{v.id:>4} {v.source:<24} {v.version_label:<16} networks {v.record_count:>9} "
                          f"{'ACTIVE' if v.is_active else 'inactive':<8} {v.sha256[:16]}…")
        elif args.cmd == "activate":
            activate_version(engine, args.version_id, actor)
            print(f"version {args.version_id} is now active")
        elif args.cmd == "lookup":
            with engine.connect() as conn:
                r = lookup(conn, args.ip)
            print(f"{r['ip']}: country {r['country']} region {r['region']} city {r['city']} "
                  f"({r['latitude']}, {r['longitude']}) AS{r['asn']} {r['as_org']}")
            print(f"  {r['caveat']}")
    except (GeoLoadError, SearchError, ValueError, OSError) as exc:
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
