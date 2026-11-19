"""Command line for operators and file ingestion (SEC-04). No HTTP endpoint yet: data APIs need SEC-06 auth.

    cd backend
    .venv\\Scripts\\python -m app.ingest operator-add --code SIM_MOBILE_A --name "Bharat Demo Mobile (synthetic)" --type mobile --mcc 404 --mnc 99
    .venv\\Scripts\\python -m app.ingest ingest ..\\data\\generated\\world-42\\cgnat_pba.log --operator SIM_MOBILE_A --kind cgnat_log --received-by "Insp. Example" --legal-ref CASE-2026-001
    .venv\\Scripts\\python -m app.ingest batches
"""
from __future__ import annotations

import argparse
import getpass
import sys
import uuid
from pathlib import Path

from sqlalchemy import text
from sqlalchemy.exc import IntegrityError, OperationalError

from app.ipdr.config import ConfigurationError, Settings, get_settings
from app.ipdr.db import build_engine
from app.ipdr.ingest.parsers import PARSERS
from app.ipdr.security.audit import Actor
from app.ipdr.ingest.service import (
    SUPPORTED_TRANSPORTS, DuplicateFileError, IngestError, ingest_file, process_batch, register_operator,
    set_subscriber_networks,
)


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="python -m app.ingest", description="IPDR file intake and ingestion")
    sub = p.add_subparsers(dest="cmd", required=True)

    a = sub.add_parser("operator-add", help="register an operator")
    a.add_argument("--code", required=True)
    a.add_argument("--name", required=True)
    a.add_argument("--type", required=True, choices=["mobile", "fixed", "isp"])
    a.add_argument("--mcc")
    a.add_argument("--mnc")
    a.add_argument("--timezone", default="Asia/Kolkata")
    a.add_argument("--subscriber-networks", default="", help="comma-separated CIDRs, e.g. 100.64.0.0/10")

    nw = sub.add_parser("operator-networks", help="set an operator's subscriber networks (orients flow records)")
    nw.add_argument("--code", required=True)
    nw.add_argument("--set", required=True, help="comma-separated CIDRs")

    sub.add_parser("operators", help="list operators")

    i = sub.add_parser("ingest", help="receive a file (custody record) and load it")
    i.add_argument("file", type=Path)
    i.add_argument("--operator", required=True, help="operator code")
    i.add_argument("--kind", required=True, choices=sorted(PARSERS))
    i.add_argument("--received-by", required=True, help="officer who received the file")
    i.add_argument("--legal-ref", help="court order / legal request reference")
    i.add_argument("--transport", default="usb", choices=SUPPORTED_TRANSPORTS)

    r = sub.add_parser("retry", help="re-run a failed or interrupted batch (same custody record, attempt + 1)")
    r.add_argument("batch_id", type=uuid.UUID)

    b = sub.add_parser("batches", help="list recent batches")
    b.add_argument("--limit", type=int, default=20)
    return p


def _print_result(proc) -> None:
    if proc.status == "completed":
        print(f"  status completed: received {proc.received}, parsed {proc.parsed}, rejected {proc.rejected}")
        for table, n in sorted(proc.rows.items()):
            print(f"  rows written to {table}: {n}")
        for code, n in proc.reject_reasons.items():
            print(f"  rejects {code}: {n}")
        if proc.rows.get("ipdr_flow"):
            print(f"  threat-intel matches (real-time): {proc.ti_matches}")
    else:
        print(f"  status failed: {proc.error}")


def main(argv: list[str] | None = None, settings: Settings | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        settings = settings or get_settings()
    except ConfigurationError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2
    engine = build_engine(settings)
    actor = Actor(None, f"cli:{getpass.getuser()}"[:64])   # host access = CLI access (README L-21)
    try:
        if args.cmd == "operator-add":
            op_id = register_operator(engine, code=args.code, name=args.name, operator_type=args.type,
                                      mcc=args.mcc, mnc=args.mnc, timezone_name=args.timezone,
                                      subscriber_networks=args.subscriber_networks.split(","), actor=actor)
            print(f"operator {args.code} registered (id {op_id})")
        elif args.cmd == "operator-networks":
            nets = set_subscriber_networks(engine, args.code, args.set.split(","), actor)
            print(f"operator {args.code} subscriber networks: {', '.join(nets) or '(none)'}")
        elif args.cmd == "operators":
            with engine.connect() as conn:
                for r in conn.execute(text("SELECT id, code, name, operator_type, timezone, active, "
                                           "subscriber_networks FROM operators ORDER BY id")):
                    nets = ",".join(str(n) for n in r.subscriber_networks) or "-"
                    print(f"{r.id:>4} {r.code:<20} {r.operator_type:<7} {r.timezone:<16} "
                          f"{'active' if r.active else 'inactive'}  nets={nets}  {r.name}")
        elif args.cmd == "ingest":
            intake, proc = ingest_file(engine, settings, args.file, operator_code=args.operator, data_kind=args.kind,
                                       received_by=args.received_by, legal_ref=args.legal_ref, transport=args.transport,
                                       actor=actor)
            print(f"batch {intake.batch_id}  sha256 {intake.sha256}  {intake.size} bytes")
            _print_result(proc)
            return 0 if proc.status == "completed" else 1
        elif args.cmd == "retry":
            proc = process_batch(engine, settings, args.batch_id, retry=True, actor=actor)
            print(f"batch {args.batch_id}")
            _print_result(proc)
            return 0 if proc.status == "completed" else 1
        elif args.cmd == "batches":
            with engine.connect() as conn:
                rows = conn.execute(text(
                    "SELECT b.id, o.code, b.data_kind, b.status, b.records_received, b.records_parsed, "
                    "b.records_rejected, b.original_filename, b.received_at FROM ingest_batches b "
                    "JOIN operators o ON o.id = b.operator_id ORDER BY b.created_at DESC LIMIT :n"), {"n": args.limit})
                for r in rows:
                    print(f"{r.id}  {r.received_at:%Y-%m-%d %H:%M}  {r.code:<14} {r.data_kind:<12} {r.status:<9} "
                          f"recv {r.records_received:>7} ok {r.records_parsed:>7} rej {r.records_rejected:>4}  "
                          f"{r.original_filename}")
    except DuplicateFileError as exc:
        print(f"REFUSED: {exc}", file=sys.stderr)
        return 1
    except (IngestError, ValueError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    except IntegrityError as exc:
        print(f"ERROR: rejected by the database: {exc.orig.diag.message_primary}", file=sys.stderr)
        return 1
    except OperationalError:
        print("ERROR: database unavailable", file=sys.stderr)
        return 1
    finally:
        engine.dispose()
    return 0
