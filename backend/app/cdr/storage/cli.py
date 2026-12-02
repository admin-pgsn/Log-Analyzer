"""Operational command for the encrypted file store.

    python -m app.cdr.storage.cli reconcile [--deep] [--stale-minutes N]

Uses the normal D3_* settings (database URL, file store root, key provider adapter).
Prints a JSON report and exits with code 2 if any CRITICAL finding was reported.
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import timedelta

from app.cdr.core.location_config import Settings
from app.cdr.db.location_session import engine_from_settings, make_session_factory
from app.cdr.integrations.loader import load_adapter
from app.cdr.storage.file_store import build_file_store
from app.cdr.storage.reconciliation import StorageReconciler

EXIT_CRITICAL = 2


def main(argv: list[str] | None = None, settings: Settings | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m app.cdr.storage.cli")
    sub = parser.add_subparsers(dest="command", required=True)
    rec = sub.add_parser("reconcile", help="reconcile file store and database")
    rec.add_argument("--deep", action="store_true", help="decrypt-verify every final file")
    rec.add_argument("--stale-minutes", type=int, default=None, help="staging age threshold")
    args = parser.parse_args(argv)

    settings = settings or Settings()  # type: ignore[call-arg]
    engine = engine_from_settings(settings)
    try:
        store = build_file_store(
            settings, make_session_factory(engine), load_adapter("key_provider", settings)
        )
        minutes = (
            settings.staging_stale_minutes if args.stale_minutes is None else args.stale_minutes
        )
        if minutes < 0:
            parser.error("--stale-minutes must be 0 or greater")
        report = StorageReconciler(store).run(
            stale_after=timedelta(minutes=minutes), deep=args.deep
        )
    finally:
        engine.dispose()

    output = {
        "started_at": report.started_at.isoformat(),
        "finished_at": report.finished_at.isoformat() if report.finished_at else None,
        "deep": report.deep,
        "counts": report.counts(),
        "findings": [
            {
                "code": f.code.value,
                "severity": f.severity.value,
                "file_id": str(f.file_id) if f.file_id else None,
                "detail": f.detail,
                "moved_to": f.moved_to,
            }
            for f in report.findings
        ],
    }
    print(json.dumps(output, indent=2))
    return EXIT_CRITICAL if report.critical else 0


if __name__ == "__main__":
    sys.exit(main())
