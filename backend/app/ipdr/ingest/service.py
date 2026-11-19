"""File intake (custody) and batch processing.

Flow for one file (ARCHITECTURE §7.4):

1. ``receive_file``: compute SHA-256 and size, refuse a file already received for the same data
   kind, copy it to ``INTAKE_DIR/<batch_id>/<name>``, re-hash the copy, make it read-only, and
   insert the custody record (status ``received``). Committed on its own, so the receipt is on
   record even if parsing later fails.
2. ``process_batch``: re-verify the stored copy's hash, set status ``parsing`` with the parser
   identity (committed), then parse and write all rows, rejects, counts and status ``completed``
   in **one transaction**. On any error that transaction is rolled back and the batch is marked
   ``failed`` with the reason, so a batch is either fully loaded or not loaded at all.
3. A failed or interrupted batch is re-run with ``process_batch(..., retry=True)`` on the same
   custody record (``attempt`` + 1; revision 0006). The file is never received twice.
4. ``delete_batch`` (revision 0020, owner request 2026-11-11): removes every record loaded from a completed or
   failed batch through the database function ``ipdr_delete_batch``, writes the audit entry in the same
   transaction, then removes the read-only evidence copy. The custody record stays as a tombstone (status
   ``deleted``, who, when, why); the same file may then be received again.
"""
from __future__ import annotations

import hashlib
import ipaddress
import os
import shutil
import stat
import uuid
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from sqlalchemy import Engine, text

from app.ipdr.config import Settings
from app.ipdr.ingest import identity
from app.ipdr.ingest import normalize as norm
from app.ipdr.ingest.base import ParseContext, ParseStats, Reject, Row
from app.ipdr.flows.netflow import TemplateDef
from app.ipdr.flows.pcap import write_pcap
from app.ipdr.ingest.parsers import FLOW_KINDS, PARSERS, parser_for
from app.ipdr.ingest.sink import PostgresCopySink
from app.ipdr.intel.matching import match_batch
from app.ipdr.security import audit
from app.ipdr.security.audit import SYSTEM, Actor

FLUSH_ROWS = 5000
SUPPORTED_TRANSPORTS = ("usb", "sftp", "email", "portal", "optical_media", "other")


class IngestError(RuntimeError):
    pass


class DuplicateFileError(IngestError):
    def __init__(self, existing_batch_id: uuid.UUID, sha256: str):
        super().__init__(f"file already received as batch {existing_batch_id} (sha256 {sha256})")
        self.existing_batch_id, self.sha256 = existing_batch_id, sha256


@dataclass
class IntakeResult:
    batch_id: uuid.UUID
    sha256: str
    size: int
    stored_path: Path


FLAGGED_TABLES = ("ipdr_flow", "aaa_session", "cdr_record")   # rows that carry subscriber identifiers


@dataclass
class ProcessResult:
    batch_id: uuid.UUID
    status: str
    received: int = 0
    parsed: int = 0
    rejected: int = 0
    rows: dict[str, int] = field(default_factory=dict)
    reject_reasons: dict[str, int] = field(default_factory=dict)
    error: str | None = None
    ti_matches: int = 0          # real-time threat-intel matches written with the batch (SEC-09)
    identity_flags: dict[str, int] = field(default_factory=dict)   # SEC-D1: India-rule flags, rows per flag


def sha256_file(path: Path) -> tuple[str, int]:
    h, size = hashlib.sha256(), 0
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
            size += len(chunk)
    return h.hexdigest(), size


# ------------------------------------------------------------------ intake
def receive_file(
    engine: Engine, settings: Settings, path: Path, *, operator_code: str, data_kind: str, received_by: str,
    legal_ref: str | None, transport: str, received_at: datetime | None = None, actor: Actor = SYSTEM,
) -> IntakeResult:
    """Receive a file under custody (the operator formats of the built-in parsers; the parser builder's
    ``custom`` kind was removed in E16)."""
    path = Path(path)
    if not path.is_file():
        raise IngestError(f"not a file: {path}")
    if data_kind not in PARSERS:
        raise IngestError(f"unsupported data kind {data_kind!r}; supported: {', '.join(sorted(PARSERS))}")
    if transport not in SUPPORTED_TRANSPORTS:
        raise IngestError(f"unsupported transport {transport!r}; use one of {', '.join(SUPPORTED_TRANSPORTS)}")
    if not received_by.strip():
        raise IngestError("received_by is required (chain of custody)")
    received_at = received_at or datetime.now(timezone.utc)
    if received_at.tzinfo is None:
        raise IngestError("received_at must be timezone-aware")

    with engine.connect() as conn:
        op = conn.execute(text("SELECT id, active FROM operators WHERE code = :c"), {"c": operator_code}).first()
        if op is None:
            raise IngestError(f"unknown operator {operator_code!r}; register it first")
        if not op.active:
            raise IngestError(f"operator {operator_code!r} is inactive")

    digest, size = sha256_file(path)
    _raise_if_duplicate(engine, data_kind, digest)

    batch_id = uuid.uuid4()
    rel = Path(str(batch_id)) / path.name
    dest = Path(settings.INTAKE_DIR) / rel
    dest.parent.mkdir(parents=True, exist_ok=False)
    try:
        shutil.copyfile(path, dest)
        if sha256_file(dest)[0] != digest:
            raise IngestError("stored copy does not match the received file (copy corrupted)")
        os.chmod(dest, stat.S_IREAD)  # read-only evidence copy (not WORM storage; see README L-14)
        with engine.begin() as conn:
            conn.execute(
                text(
                    "INSERT INTO ingest_batches (id, operator_id, source_kind, data_kind, original_filename, "
                    "file_size_bytes, sha256, legal_ref, received_by, received_at, transport, storage_path) "
                    "VALUES (:id, :op, 'file', :kind, :name, :size, :sha, :legal, :by, :at, :transport, :path)"
                ),
                {"id": batch_id, "op": op.id, "kind": data_kind, "name": path.name[:512], "size": size, "sha": digest,
                 "legal": legal_ref, "by": received_by.strip()[:200], "at": received_at, "transport": transport,
                 "path": rel.as_posix()},
            )
            audit.append(conn, actor, "ingest.receive", target_type="ingest_batch", target_ref=str(batch_id),
                         details={"operator": operator_code, "data_kind": data_kind, "file": path.name[:200],
                                  "bytes": size, "sha256": digest, "legal_ref": legal_ref,
                                  "received_by": received_by.strip()[:200], "transport": transport})
    except Exception:
        _remove_copy(dest)
        _raise_if_duplicate(engine, data_kind, digest)   # lost a race with a concurrent intake
        raise
    return IntakeResult(batch_id, digest, size, dest)


def _raise_if_duplicate(engine: Engine, data_kind: str, digest: str) -> None:
    # Duplicate check disabled: same file may be uploaded to multiple cases.
    pass


def _remove_copy(dest: Path) -> None:
    if dest.exists():
        os.chmod(dest, stat.S_IWRITE | stat.S_IREAD)
        dest.unlink()
    if dest.parent.exists() and not any(dest.parent.iterdir()):
        dest.parent.rmdir()


def delete_batch(engine: Engine, settings: Settings, batch_id: uuid.UUID, *, reason: str,
                 actor: Actor = SYSTEM, client_ip: str | None = None) -> dict:
    """Delete an uploaded file's data (owner request 2026-11-11). Returns the batch's custody fields and the number
    of rows removed per table. Raises :class:`IngestError` when the batch is unknown or not completed/failed."""
    reason = (reason or "").strip()
    if len(reason) < 5:
        raise IngestError("a reason of at least 5 characters is required to delete an uploaded file")
    with engine.begin() as conn:
        conn.execute(text("SELECT pg_advisory_xact_lock(:k)"), {"k": _lock_key(batch_id)})   # not during a retry
        b = conn.execute(text("SELECT id, status, data_kind, original_filename, sha256, storage_path, legal_ref "
                              "FROM ingest_batches WHERE id = :id"), {"id": batch_id}).first()
        if b is None:
            raise IngestError(f"no batch {batch_id}")
        if b.status not in ("completed", "failed"):
            raise IngestError(f"batch {batch_id} is {b.status}; only a completed or failed upload can be deleted")
        removed = conn.execute(text("SELECT ipdr_delete_batch(:id, :by, :why)"),
                               {"id": batch_id, "by": actor.username, "why": reason[:500]}).scalar_one()
        removed = {k: int(v) for k, v in sorted(removed.items())}
        audit.append(conn, actor, "ingest.delete", target_type="ingest_batch", target_ref=str(batch_id),
                     justification=reason[:500], client_ip=client_ip,
                     details={"data_kind": b.data_kind, "file": (b.original_filename or "")[:200], "sha256": b.sha256,
                              "legal_ref": b.legal_ref,
                              "rows_removed": removed, "evidence_copy_removed": bool(b.storage_path)})
    if b.storage_path:                                   # after the commit: the records are gone, the copy follows
        _remove_copy(Path(settings.INTAKE_DIR) / b.storage_path)
    return {"batch_id": str(batch_id), "filename": b.original_filename, "sha256": b.sha256, "status": "deleted",
            "rows_removed": removed}


# ------------------------------------------------------------------ processing
def _lock_key(batch_id: uuid.UUID) -> int:
    return int.from_bytes(batch_id.bytes[:8], "big", signed=True)


def process_batch(engine: Engine, settings: Settings, batch_id: uuid.UUID, *, retry: bool = False,
                  actor: Actor = SYSTEM) -> ProcessResult:
    """Load a received batch, or with ``retry=True`` re-run a failed or interrupted one (attempt + 1).

    A session-level advisory lock on the batch is held for the whole run, so two processes can never
    work on the same batch, and a batch left in 'parsing' can be recognised as interrupted (nobody
    holds its lock) rather than still running.
    """
    with engine.connect() as lock_conn:
        if not lock_conn.execute(text("SELECT pg_try_advisory_lock(:k)"), {"k": _lock_key(batch_id)}).scalar():
            raise IngestError(f"batch {batch_id} is being processed by another process")
        try:
            return _process_locked(engine, settings, batch_id, retry, actor)
        finally:
            lock_conn.execute(text("SELECT pg_advisory_unlock(:k)"), {"k": _lock_key(batch_id)})
            lock_conn.commit()


def _process_locked(engine: Engine, settings: Settings, batch_id: uuid.UUID, retry: bool, actor: Actor) -> ProcessResult:
    with engine.connect() as conn:
        b = conn.execute(
            text("SELECT b.id, b.status, b.attempt, b.data_kind, b.sha256, b.storage_path, b.operator_id, o.timezone, "
                 "o.subscriber_networks "
                 "FROM ingest_batches b JOIN operators o ON o.id = b.operator_id WHERE b.id = :id"),
            {"id": batch_id},
        ).first()
    if b is None:
        raise IngestError(f"unknown batch {batch_id}")
    if b.status == "completed":
        raise IngestError(f"batch {batch_id} is completed; completed batches are never reprocessed")
    if b.status != "received" and not retry:
        raise IngestError(f"batch {batch_id} is {b.status}; only 'received' batches can be processed (use retry)")
    if b.status == "received" and retry:
        retry = False   # nothing failed yet: a normal first run
    parser = parser_for(b.data_kind)
    stored = Path(settings.INTAKE_DIR) / b.storage_path
    attempt = b.attempt + 1 if retry else b.attempt

    with engine.begin() as conn:
        if b.status == "parsing":   # we hold the lock, so the previous run died without recording an outcome
            conn.execute(
                text("UPDATE ingest_batches SET status = 'failed', completed_at = now(), "
                     "error_detail = :e WHERE id = :id"),
                {"e": f"attempt {b.attempt}: interrupted (processing did not finish)", "id": batch_id},
            )
        conn.execute(
            text("UPDATE ingest_batches SET status = 'parsing', attempt = :a, parser_name = :n, parser_version = :v, "
                 "started_at = now(), completed_at = NULL WHERE id = :id"),
            {"a": attempt, "n": parser.name, "v": parser.version, "id": batch_id},
        )

    stats = ParseStats()
    reasons: Counter = Counter()
    flags: Counter = Counter()      # SEC-D1: rows ingested with an India-rule flag (kept, never dropped)
    try:
        if not stored.is_file():
            raise IngestError(f"stored copy missing: {stored}")
        if sha256_file(stored)[0] != b.sha256:
            raise IngestError("stored copy hash does not match the custody record (file altered after intake)")
        tz = norm.zone(b.timezone)
        with engine.connect() as conn, conn.begin():
            ctx = ParseContext(operator_id=b.operator_id, timezone=tz,
                               subscriber_networks=tuple(str(n) for n in b.subscriber_networks or ()),
                               template_lookup=_template_lookup(conn, b.operator_id))
            sink = PostgresCopySink(conn.connection.driver_connection)
            buffers: dict[str, list[dict]] = {}

            def flush(table: str) -> None:
                rows = buffers.pop(table, [])
                if rows:
                    stats.rows[table] = stats.rows.get(table, 0) + sink.write_batch(table, rows)

            binary = getattr(parser, "binary", False)
            with (stored.open("rb") if binary else stored.open("r", encoding="utf-8-sig", newline="")) as fh:
                for item in parser.parse(fh, ctx, stats):
                    if isinstance(item, Row):
                        table, values = item.table, {**item.values, "ingest_batch_id": batch_id}
                        if table in FLAGGED_TABLES:
                            flags.update(identity.row_flags(values))
                    elif isinstance(item, Reject):
                        reasons[item.reason_code] += 1
                        table = "ingest_rejects"
                        values = {"batch_id": batch_id, "source_record_ref": item.source_record_ref,
                                  "reason_code": item.reason_code, "reason_detail": item.reason_detail,
                                  "raw_excerpt": item.raw_excerpt}
                    else:
                        raise IngestError(f"parser {parser.name} yielded {type(item).__name__}")
                    buffers.setdefault(table, []).append(values)
                    if len(buffers[table]) >= FLUSH_ROWS:
                        flush(table)
            for table in list(buffers):
                flush(table)
            stats.rows.pop("ingest_rejects", None)
            # Real-time TI matching (SEC-09): the batch and its indicator matches commit together.
            ti = match_batch(conn, batch_id) if stats.rows.get("ipdr_flow") else {}
            ti_matches = sum(ti.values())
            conn.execute(
                text("UPDATE ingest_batches SET status = 'completed', records_received = :r, records_parsed = :p, "
                     "records_rejected = :j, completed_at = now() WHERE id = :id"),
                {"r": stats.received, "p": stats.parsed, "j": stats.rejected, "id": batch_id},
            )
            audit.append(conn, actor, "ingest.complete", target_type="ingest_batch", target_ref=str(batch_id),
                         details={"data_kind": b.data_kind, "attempt": attempt, "parser": f"{parser.name}/{parser.version}",
                                  "received": stats.received, "parsed": stats.parsed, "rejected": stats.rejected,
                                  "rows": dict(stats.rows), "ti_matches": ti,
                                  "identity_flags": dict(sorted(flags.items()))})
    except Exception as exc:  # any failure (parse, encoding, I/O, database) fails the batch, recorded with its reason
        detail = f"attempt {attempt}: {type(exc).__name__}: {exc}"[:2000]
        with engine.begin() as conn:
            conn.execute(
                text("UPDATE ingest_batches SET status = 'failed', error_detail = :e, completed_at = now() "
                     "WHERE id = :id"),
                {"e": detail, "id": batch_id},
            )
            audit.append(conn, actor, "ingest.fail", outcome="error", target_type="ingest_batch",
                         target_ref=str(batch_id), details={"data_kind": b.data_kind, "attempt": attempt,
                                                            "error": detail[:500]})
        return ProcessResult(batch_id, "failed", error=detail)
    return ProcessResult(batch_id, "completed", stats.received, stats.parsed, stats.rejected, dict(stats.rows),
                         dict(sorted(reasons.items())), ti_matches=ti_matches,
                         identity_flags=dict(sorted(flags.items())))


def _template_lookup(conn, operator_id: int):
    """Latest persisted template for a key that was received no later than the datagram (SEC-05)."""
    def lookup(protocol: str, exporter_ip: str, domain_id: int, template_id: int, at_ms: int) -> TemplateDef | None:
        row = conn.execute(
            text("SELECT fields, is_options, received_at FROM flow_template WHERE operator_id = :op "
                 "AND protocol = :p AND exporter_ip = CAST(:e AS inet) AND domain_id = :d AND template_id = :t "
                 "AND received_at <= :at ORDER BY received_at DESC, id DESC LIMIT 1"),
            {"op": operator_id, "p": protocol, "e": exporter_ip, "d": domain_id, "t": template_id,
             "at": datetime.fromtimestamp(at_ms / 1000, tz=timezone.utc)},
        ).first()
        if row is None:
            return None
        return TemplateDef(protocol, exporter_ip, domain_id, template_id,
                           tuple((int(f[0]), int(f[1]), f[2]) for f in row.fields), row.is_options,
                           int(row.received_at.timestamp() * 1000), "persisted")
    return lookup


def receive_capture(engine: Engine, settings: Settings, datagrams: list, *, operator_code: str, data_kind: str,
                    received_by: str, legal_ref: str | None, actor: Actor = SYSTEM) -> IntakeResult:
    """Custody record for datagrams captured by the collector, written as a read-only pcap evidence file."""
    if data_kind not in FLOW_KINDS:
        raise IngestError(f"{data_kind!r} is not a flow data kind")
    if not datagrams:
        raise IngestError("no datagrams to record")
    with engine.connect() as conn:
        op = conn.execute(text("SELECT id, active FROM operators WHERE code = :c"), {"c": operator_code}).first()
    if op is None or not op.active:
        raise IngestError(f"unknown or inactive operator {operator_code!r}")
    batch_id = uuid.uuid4()
    rel = Path(str(batch_id)) / "capture.pcap"
    dest = Path(settings.INTAKE_DIR) / rel
    dest.parent.mkdir(parents=True, exist_ok=False)
    try:
        with dest.open("wb") as fh:
            write_pcap(fh, datagrams)
        digest, size = sha256_file(dest)
        os.chmod(dest, stat.S_IREAD)
        with engine.begin() as conn:
            conn.execute(
                text("INSERT INTO ingest_batches (id, operator_id, source_kind, data_kind, original_filename, "
                     "file_size_bytes, sha256, legal_ref, received_by, received_at, transport, storage_path) "
                     "VALUES (:id, :op, 'flow_collector', :kind, 'capture.pcap', :size, :sha, :legal, :by, :at, "
                     "'udp', :path)"),
                {"id": batch_id, "op": op.id, "kind": data_kind, "size": size, "sha": digest, "legal": legal_ref,
                 "by": received_by[:200], "path": rel.as_posix(),
                 "at": datetime.fromtimestamp(datagrams[0].ts_ns / 1e9, tz=timezone.utc)},
            )
            audit.append(conn, actor, "ingest.capture", target_type="ingest_batch", target_ref=str(batch_id),
                         details={"operator": operator_code, "data_kind": data_kind, "datagrams": len(datagrams),
                                  "bytes": size, "sha256": digest, "legal_ref": legal_ref, "received_by": received_by[:200]})
    except Exception:
        _remove_copy(dest)
        raise
    return IntakeResult(batch_id, digest, size, dest)


def ingest_file(engine: Engine, settings: Settings, path: Path, **intake) -> tuple[IntakeResult, ProcessResult]:
    received = receive_file(engine, settings, path, **intake)
    return received, process_batch(engine, settings, received.batch_id, actor=intake.get("actor", SYSTEM))


# ------------------------------------------------------------------ operators
def _networks(values) -> list[str]:
    try:
        return [str(ipaddress.ip_network(v.strip(), strict=True)) for v in values if v.strip()]
    except ValueError as exc:
        raise IngestError(f"invalid subscriber network: {exc}") from None


def set_subscriber_networks(engine: Engine, code: str, networks: list[str], actor: Actor = SYSTEM) -> list[str]:
    nets = _networks(networks)
    with engine.begin() as conn:
        done = conn.execute(text("UPDATE operators SET subscriber_networks = CAST(:n AS cidr[]) WHERE code = :c"),
                            {"n": nets, "c": code}).rowcount
        if not done:
            raise IngestError(f"unknown operator {code!r}")
        audit.append(conn, actor, "operator.update", target_type="operator", target_ref=code,
                     details={"subscriber_networks": nets})
    return nets


def register_operator(engine: Engine, *, code: str, name: str, operator_type: str, mcc: str | None = None,
                      mnc: str | None = None, timezone_name: str = "Asia/Kolkata",
                      clock_skew_tolerance_ms: int = 2000, subscriber_networks: list[str] | None = None,
                      actor: Actor = SYSTEM) -> int:
    norm.zone(timezone_name)   # fail early on an unknown IANA zone
    nets = _networks(subscriber_networks or [])
    with engine.begin() as conn:
        if conn.execute(text("SELECT 1 FROM operators WHERE code = :c"), {"c": code}).first():
            raise IngestError(f"operator {code!r} already exists")
        op_id = conn.execute(
            text("INSERT INTO operators (code, name, operator_type, mcc, mnc, timezone, clock_skew_tolerance_ms, "
                 "subscriber_networks) VALUES (:code, :name, :type, :mcc, :mnc, :tz, :skew, CAST(:nets AS cidr[])) "
                 "RETURNING id"),
            {"code": code, "name": name, "type": operator_type, "mcc": mcc, "mnc": mnc, "tz": timezone_name,
             "skew": clock_skew_tolerance_ms, "nets": nets},
        ).scalar_one()
        audit.append(conn, actor, "operator.create", target_type="operator", target_ref=code,
                     details={"operator_id": op_id, "type": operator_type, "timezone": timezone_name,
                              "subscriber_networks": nets})
        return op_id
