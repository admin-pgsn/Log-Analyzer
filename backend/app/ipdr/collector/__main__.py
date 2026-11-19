"""Run the flow collector:  cd backend; .venv\\Scripts\\python -m app.collector --operator SIM_MOBILE_A

Listens on 127.0.0.1:2055 (NetFlow v5/v9, IPFIX) and 127.0.0.1:6343 (sFlow v5). Stop with Ctrl+C;
buffered datagrams are flushed into a final batch before exit. ``--duration`` stops after N seconds.
"""
from __future__ import annotations

import argparse
import logging
import sys
import threading

from app.ipdr.collector.collector import FlowCollector
from app.ipdr.config import ConfigurationError, get_settings
from app.ipdr.db import build_engine


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="python -m app.collector", description="IPDR flow collector (localhost)")
    p.add_argument("--operator", required=True, help="operator code the flows belong to")
    p.add_argument("--netflow-port", type=int, default=2055)
    p.add_argument("--sflow-port", type=int, default=6343)
    p.add_argument("--flush-datagrams", type=int, default=1000)
    p.add_argument("--flush-seconds", type=float, default=30.0)
    p.add_argument("--legal-ref", help="legal reference recorded on every batch")
    p.add_argument("--duration", type=float, help="stop after this many seconds")
    args = p.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    try:
        settings = get_settings()
    except ConfigurationError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2
    engine = build_engine(settings)
    stop = threading.Event()
    try:
        collector = FlowCollector(engine, settings, operator_code=args.operator, netflow_port=args.netflow_port,
                                  sflow_port=args.sflow_port, flush_datagrams=args.flush_datagrams,
                                  flush_seconds=args.flush_seconds, legal_ref=args.legal_ref)
    except OSError as exc:
        print(f"ERROR: cannot listen: {exc}", file=sys.stderr)
        return 1
    print(f"listening on 127.0.0.1:{collector.netflow_port} (NetFlow/IPFIX) and :{collector.sflow_port} (sFlow); "
          "Ctrl+C to stop", flush=True)
    if args.duration:
        threading.Timer(args.duration, stop.set).start()
    try:
        stats = collector.run(stop)
    except KeyboardInterrupt:
        stop.set()
        stats = collector.stats
    finally:
        engine.dispose()
    print(f"datagrams: {stats.datagrams}  unknown: {stats.unknown}  batches: {len(stats.batches)}")
    failed = [b for b in stats.batches if not hasattr(b[2], "status") or b[2].status != "completed"]
    for kind, batch_id, result in stats.batches:
        status = getattr(result, "status", result)
        print(f"  {kind:<11} {batch_id}  {status}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
