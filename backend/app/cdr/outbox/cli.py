"""Operational commands for outbox delivery (Step 6).

    python -m app.cdr.outbox.cli dispatch [--once] [--max-batches N] [--worker-id ID]
                                      [--aggregate-prefix P]
    python -m app.cdr.outbox.cli run [--worker-id ID]              # long-running worker
    python -m app.cdr.outbox.cli reconcile [--stale-minutes N] [--verify-delivered]
                                       [--redeliver-missing] [--aggregate-prefix P]
    python -m app.cdr.outbox.cli status
    python -m app.cdr.outbox.cli replay --event-id UUID --actor ID --note TEXT

Uses the normal D3_* settings (database URL, audit/custody store adapters). Output is JSON
and never contains event payloads. ``reconcile`` exits with code 2 on any CRITICAL finding;
``replay`` exits with code 3 when the event cannot be replayed.
"""

from __future__ import annotations

import argparse
import json
import signal
import sys
import threading
import uuid
from datetime import timedelta

from app.cdr.core.location_config import Settings
from app.cdr.db.location_session import engine_from_settings, make_session_factory
from app.cdr.outbox.delivery import (
    OutboxDispatcher,
    OutboxStateError,
    load_destinations,
    replay_dead_letter,
)
from app.cdr.outbox.reconciliation import OutboxReconciler, outbox_metrics

EXIT_CRITICAL = 2
EXIT_REFUSED = 3


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m app.cdr.outbox.cli")
    sub = parser.add_subparsers(dest="command", required=True)
    dispatch = sub.add_parser("dispatch", help="deliver due events, then exit")
    dispatch.add_argument("--once", action="store_true", help="process a single batch only")
    dispatch.add_argument("--max-batches", type=int, default=1000)
    dispatch.add_argument("--worker-id", default=None)
    dispatch.add_argument("--aggregate-prefix", default=None, help="only these aggregates")
    run = sub.add_parser("run", help="long-running dispatcher (stops on SIGINT/SIGTERM)")
    run.add_argument("--worker-id", default=None)
    rec = sub.add_parser("reconcile", help="detect and resolve undelivered events")
    rec.add_argument("--stale-minutes", type=int, default=None)
    rec.add_argument("--verify-delivered", action="store_true")
    rec.add_argument("--redeliver-missing", action="store_true")
    rec.add_argument("--aggregate-prefix", default=None, help="only these aggregates")
    sub.add_parser("status", help="delivery metrics")
    replay = sub.add_parser("replay", help="manually replay one dead-lettered event (audited)")
    replay.add_argument("--event-id", required=True, type=uuid.UUID)
    replay.add_argument("--actor", required=True)
    replay.add_argument("--note", required=True)
    return parser


def main(argv: list[str] | None = None, settings: Settings | None = None) -> int:
    parser = _parser()
    args = parser.parse_args(argv)
    if args.command == "reconcile":
        if args.redeliver_missing and not args.verify_delivered:
            parser.error("--redeliver-missing requires --verify-delivered")
        if args.stale_minutes is not None and args.stale_minutes < 0:
            parser.error("--stale-minutes must be 0 or greater")
    if args.command == "dispatch" and args.max_batches < 1:
        parser.error("--max-batches must be 1 or greater")

    settings = settings or Settings()  # type: ignore[call-arg]
    engine = engine_from_settings(settings)
    code = 0
    try:
        sessions = make_session_factory(engine)
        if args.command == "status":
            output: dict = outbox_metrics(sessions)
        elif args.command == "replay":
            try:
                replay_dead_letter(sessions, args.event_id, actor=args.actor, note=args.note)
                output = {"replayed": str(args.event_id)}
            except (OutboxStateError, ValueError) as exc:
                output = {"replayed": None, "error": str(exc)}
                code = EXIT_REFUSED
        elif args.command in ("dispatch", "run"):
            dispatcher = OutboxDispatcher.from_settings(
                settings,
                sessions,
                load_destinations(settings),
                worker_id=args.worker_id,
                aggregate_prefix=getattr(args, "aggregate_prefix", None),
            )
            if args.command == "run":
                stop = threading.Event()
                for sig in (signal.SIGINT, signal.SIGTERM):
                    signal.signal(sig, lambda *_: stop.set())
                stats = dispatcher.run_forever(stop, settings.outbox_poll_seconds)
            elif args.once:
                stats = dispatcher.run_once()
            else:
                stats = dispatcher.drain(args.max_batches)
            output = {"worker_id": dispatcher.worker_id, **stats.as_dict()}
        else:
            minutes = (
                settings.outbox_stale_minutes if args.stale_minutes is None else args.stale_minutes
            )
            report = OutboxReconciler(
                sessions,
                load_destinations(settings),
                max_attempts=settings.outbox_max_attempts,
                timeout_seconds=settings.outbox_delivery_timeout_seconds,
                aggregate_prefix=args.aggregate_prefix,
            ).run(
                stale_after=timedelta(minutes=minutes),
                verify_delivered=args.verify_delivered,
                redeliver_missing=args.redeliver_missing,
            )
            output = {
                "started_at": report.started_at.isoformat(),
                "finished_at": report.finished_at.isoformat() if report.finished_at else None,
                "verify_delivered": report.verify_delivered,
                "verified": report.verified,
                "counts": report.counts(),
                "findings": [
                    {
                        "code": f.code.value,
                        "severity": f.severity.value,
                        "event_id": str(f.event_id),
                        "event_kind": f.event_kind,
                        "detail": f.detail,
                    }
                    for f in report.findings
                ],
            }
            code = EXIT_CRITICAL if report.critical else 0
    finally:
        engine.dispose()
    print(json.dumps(output, indent=2))
    return code


if __name__ == "__main__":
    sys.exit(main())
