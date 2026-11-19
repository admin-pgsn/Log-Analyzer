"""UDP flow collector (SEC-05): NetFlow v5/v9 and IPFIX on one port, sFlow v5 on another; localhost only.

Datagrams are buffered per protocol exactly as received (with receive time and exporter address).
A buffer is flushed into one batch when it reaches ``flush_datagrams`` or is older than
``flush_seconds``, and on shutdown:

1. ``receive_capture`` writes the datagrams as a read-only pcap evidence file and the custody record
   (``source_kind = flow_collector``);
2. ``process_batch`` decodes that capture with the flow parser plugin and loads ``ipdr_flow``, exactly
   like a received file (one transaction, rejects, retry).

Stage 1 design limits (README L-19): single thread; while a batch is written, incoming datagrams wait
in the OS socket buffer (enlarged to 4 MiB), so very high rates can drop packets; drops are not
detectable by the collector itself (sequence numbers are not checked).
"""
from __future__ import annotations

import logging
import selectors
import socket
import struct
import threading
import time
from dataclasses import dataclass, field

from sqlalchemy import Engine

from app.ipdr.config import Settings
from app.ipdr.flows.pcap import Datagram
from app.ipdr.ingest.service import IngestError, ProcessResult, process_batch, receive_capture
from app.ipdr.security.audit import Actor

log = logging.getLogger("ipdr.collector")
LOOPBACK = {"127.0.0.1", "::1", "localhost"}
NETFLOW_VERSIONS = {5: "netflow_v5", 9: "netflow_v9", 10: "ipfix"}


@dataclass
class CollectorStats:
    datagrams: dict[str, int] = field(default_factory=dict)
    unknown: int = 0
    batches: list = field(default_factory=list)       # (data_kind, batch_id, ProcessResult | error string)


class FlowCollector:
    def __init__(self, engine: Engine, settings: Settings, *, operator_code: str, host: str = "127.0.0.1",
                 netflow_port: int = 2055, sflow_port: int = 6343, flush_datagrams: int = 1000,
                 flush_seconds: float = 30.0, legal_ref: str | None = None, allow_non_loopback: bool = False):
        if host not in LOOPBACK and not allow_non_loopback:
            raise ValueError("Stage 1 collector listens on localhost only (README §4 local endpoints)")
        if flush_datagrams < 1 or flush_seconds <= 0:
            raise ValueError("flush thresholds must be positive")
        self.engine, self.settings, self.operator_code = engine, settings, operator_code
        self.flush_datagrams, self.flush_seconds, self.legal_ref = flush_datagrams, flush_seconds, legal_ref
        self.stats = CollectorStats()
        self._buffers: dict[str, list[Datagram]] = {}
        self._first_ts: dict[str, float] = {}
        self._sel = selectors.DefaultSelector()
        self._socks = []
        for role, port in (("netflow", netflow_port), ("sflow", sflow_port)):
            s = socket.socket(socket.AF_INET6 if ":" in host else socket.AF_INET, socket.SOCK_DGRAM)
            s.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4 * 1024 * 1024)
            s.bind((host, port))
            s.setblocking(False)
            self._sel.register(s, selectors.EVENT_READ, role)
            self._socks.append(s)
        self.netflow_port = self._socks[0].getsockname()[1]
        self.sflow_port = self._socks[1].getsockname()[1]
        self.host = host
        self.received_by = f"collector {host}:{self.netflow_port}/{self.sflow_port}"
        self.actor = Actor(None, "collector")

    # ------------------------------------------------------------------ main loop
    def run(self, stop: threading.Event) -> CollectorStats:
        try:
            try:
                while not stop.is_set():
                    for key, _ in self._sel.select(timeout=0.2):
                        self._drain(key.fileobj, key.data)
                    self._flush_due()
            except KeyboardInterrupt:     # Ctrl+C: stop receiving, but still record what was buffered
                log.info("interrupted; flushing buffered datagrams")
            for key, _ in self._sel.select(timeout=0):    # pick up anything already queued
                self._drain(key.fileobj, key.data)
            for kind in list(self._buffers):
                self._flush(kind)
        finally:
            self.close()
        return self.stats

    def close(self) -> None:
        for s in self._socks:
            try:
                self._sel.unregister(s)
            except (KeyError, ValueError):
                pass
            s.close()
        self._socks = []

    def _drain(self, sock: socket.socket, role: str) -> None:
        while True:
            try:
                data, addr = sock.recvfrom(65535)
            except BlockingIOError:
                return
            except ConnectionResetError:      # Windows reports ICMP port-unreachable on UDP sockets; ignore
                continue
            kind = self._classify(role, data)
            if kind is None:
                self.stats.unknown += 1
                continue
            local = sock.getsockname()
            self._buffers.setdefault(kind, []).append(
                Datagram(time.time_ns(), addr[0], addr[1], local[0], local[1], data))
            self._first_ts.setdefault(kind, time.monotonic())
            self.stats.datagrams[kind] = self.stats.datagrams.get(kind, 0) + 1
            if len(self._buffers[kind]) >= self.flush_datagrams:
                self._flush(kind)

    @staticmethod
    def _classify(role: str, data: bytes) -> str | None:
        if role == "sflow":
            return "sflow" if len(data) >= 4 and struct.unpack_from("!I", data)[0] == 5 else None
        return NETFLOW_VERSIONS.get(struct.unpack_from("!H", data)[0]) if len(data) >= 2 else None

    def _flush_due(self) -> None:
        now = time.monotonic()
        for kind, first in list(self._first_ts.items()):
            if now - first >= self.flush_seconds:
                self._flush(kind)

    def _flush(self, kind: str) -> None:
        datagrams = self._buffers.pop(kind, [])
        self._first_ts.pop(kind, None)
        if not datagrams:
            return
        try:
            intake = receive_capture(self.engine, self.settings, datagrams, operator_code=self.operator_code,
                                     data_kind=kind, received_by=self.received_by, legal_ref=self.legal_ref,
                                     actor=self.actor)
        except Exception as exc:   # the capture could not be recorded: keep running, report it
            log.error("could not record %d %s datagrams: %s", len(datagrams), kind, exc)
            self.stats.batches.append((kind, None, f"intake failed: {exc}"))
            return
        try:
            result: ProcessResult | str = process_batch(self.engine, self.settings, intake.batch_id, actor=self.actor)
        except IngestError as exc:
            result = f"processing error: {exc}"
        self.stats.batches.append((kind, intake.batch_id, result))
        if isinstance(result, ProcessResult):
            log.info("batch %s %s: %s parsed=%d rejected=%d", intake.batch_id, kind, result.status, result.parsed,
                     result.rejected)
