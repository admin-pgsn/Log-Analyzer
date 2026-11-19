"""Command line for anomaly detection (SEC-12).

    cd backend
    .venv\\Scripts\\python -m app.anomaly run --from 2026-03-01T00:00:00Z --to 2026-03-15T00:00:00Z
    .venv\\Scripts\\python -m app.anomaly runs

A run stores its detections in ``anomaly`` (idempotent per model version) and is audited as
``cli:<OS account>``. Results are viewed and triaged through the API (case-bound, masked).
"""
from __future__ import annotations

import argparse
import getpass
import sys
from datetime import datetime, timezone

from sqlalchemy import text
from sqlalchemy.exc import OperationalError

from app.ipdr.analytics.anomaly import DETECTORS
from app.ipdr.analytics.search import SearchError
from app.ipdr.anomaly.service import run_detection
from app.ipdr.config import ConfigurationError, Settings, get_settings
from app.ipdr.db import build_engine
from app.ipdr.security.audit import Actor


def _ts(v: str) -> datetime:
    return datetime.fromisoformat(v.replace("Z", "+00:00"))


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="python -m app.anomaly", description="Anomaly detection runs")
    sub = p.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run", help="detect anomalies for days whose local midnight falls in the range")
    r.add_argument("--from", dest="time_from", required=True, type=_ts, help="ISO-8601 with offset")
    r.add_argument("--to", dest="time_to", required=True, type=_ts, help="ISO-8601 with offset")
    r.add_argument("--detectors", help=f"comma-separated subset of {','.join(DETECTORS)}")
    sub.add_parser("runs", help="list detection runs")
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
        if args.cmd == "run":
            dets = [d.strip() for d in args.detectors.split(",")] if args.detectors else None
            r = run_detection(engine, args.time_from, args.time_to, detectors=dets, actor=actor,
                              max_days=settings.SEARCH_MAX_DAYS)
            print(f"run {r.run_id} model {r.model_version}: {r.rows_analysed} flows analysed, {r.detections} detections, "
                  f"{r.inserted} new; geo {'used' if r.geo_available else 'not loaded (new_country/new_asn skipped)'}")
            for k, v in sorted(r.by_detector.items()):
                print(f"  {k}: {v}")
        elif args.cmd == "runs":
            with engine.connect() as conn:
                for x in conn.execute(text("SELECT id, model_version, time_from, time_to, detections, inserted, "
                                           "started_by, finished_at FROM anomaly_run ORDER BY id")):
                    print(f"{x.id:>4} {x.model_version} {x.time_from.astimezone(timezone.utc):%Y-%m-%d %H:%MZ} → "
                          f"{x.time_to.astimezone(timezone.utc):%Y-%m-%d %H:%MZ} detections {x.detections:>4} "
                          f"new {x.inserted:>4}  by {x.started_by}")
    except (SearchError, ValueError) as exc:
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
