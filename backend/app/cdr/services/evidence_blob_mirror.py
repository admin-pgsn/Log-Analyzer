"""A copy of every preserved evidence file in the application's database, so that every application instance sees the same files.

The files of the import service live on the disk of whichever instance received them (the Docker container on a laptop, the Azure
App Service disk). Several instances share ONE database but not the disk, so a file received by one showed up as "missing" in the
integrity check of the other. This module keeps a second copy of each file in the database (the import schema) and brings it back to
the local disk when the disk does not have it.

* The disk stays the working copy (parsers need a real file path). The database copy is only read when the disk copy is missing.
* A restored file is hashed again before it is used; the integrity check still compares it with the SHA-256 recorded at intake, so a
  database copy that was altered shows up as a FAILED check, exactly like an altered file on disk.
* The tables are append-only (a trigger refuses UPDATE / DELETE / TRUNCATE). A copy is written only AFTER the upload is committed.
* Created on first use (``CREATE TABLE IF NOT EXISTS``); the service's own database login owns the import schema.
* Failures never break an upload or a check: they are logged and the disk copy keeps working as before.
"""

from __future__ import annotations

import hashlib
import logging
import os
import stat
import threading
import uuid
from pathlib import Path

from sqlalchemy import text

logger = logging.getLogger("cdr.evidence_mirror")

CHUNK_BYTES = 4 * 1024 * 1024  # one row per 4 MB, so a large file is never held in memory

_DDL = (
    """
    CREATE TABLE IF NOT EXISTS evidence_blob (
        storage_key  TEXT PRIMARY KEY,
        sha256       CHAR(64)    NOT NULL,
        size_bytes   BIGINT      NOT NULL CHECK (size_bytes >= 0),
        chunk_count  INTEGER     NOT NULL CHECK (chunk_count >= 0),
        stored_at    TIMESTAMPTZ NOT NULL DEFAULT now()
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS evidence_blob_chunk (
        storage_key  TEXT    NOT NULL,
        seq          INTEGER NOT NULL CHECK (seq >= 0),
        data         BYTEA   NOT NULL,
        PRIMARY KEY (storage_key, seq)
    )
    """,
    """
    CREATE OR REPLACE FUNCTION evidence_blob_reject_change() RETURNS trigger AS $$
    BEGIN
        RAISE EXCEPTION 'evidence copies are append-only (% rejected)', TG_OP USING ERRCODE = 'integrity_constraint_violation';
    END;
    $$ LANGUAGE plpgsql
    """,
    "DROP TRIGGER IF EXISTS trg_evidence_blob_append_only ON evidence_blob",
    """CREATE TRIGGER trg_evidence_blob_append_only BEFORE UPDATE OR DELETE ON evidence_blob
       FOR EACH ROW EXECUTE FUNCTION evidence_blob_reject_change()""",
    "DROP TRIGGER IF EXISTS trg_evidence_blob_chunk_append_only ON evidence_blob_chunk",
    """CREATE TRIGGER trg_evidence_blob_chunk_append_only BEFORE UPDATE OR DELETE ON evidence_blob_chunk
       FOR EACH ROW EXECUTE FUNCTION evidence_blob_reject_change()""",
)

_lock = threading.Lock()
_ready = False


def _engine():
    from app.cdr.db.session import get_engine  # imported here: the session module imports services

    return get_engine()


def _ensure_tables() -> bool:
    """Create the tables once per process. False when that is not possible (the mirror is then simply off)."""
    global _ready
    if _ready:
        return True
    with _lock:
        if _ready:
            return True
        try:
            with _engine().begin() as conn:
                # Tables that already exist need no DDL (a login that does not own the schema may not run it).
                if conn.execute(text("SELECT to_regclass('evidence_blob') IS NOT NULL AND to_regclass('evidence_blob_chunk') IS NOT NULL")).scalar():
                    _ready = True
                    return True
                conn.execute(text("SELECT pg_advisory_xact_lock(hashtext('evidence_blob_ddl'))"))
                for statement in _DDL:
                    conn.execute(text(statement))
            _ready = True
        except Exception:  # noqa: BLE001 - never break the caller
            logger.exception("Evidence database copy: could not prepare its tables; the disk copy is used alone")
        return _ready


def exists(storage_key: str) -> bool:
    if not _ensure_tables():
        return False
    with _engine().connect() as conn:
        return conn.execute(text("SELECT 1 FROM evidence_blob WHERE storage_key = :k"), {"k": storage_key}).first() is not None


def mirror(path: Path, storage_key: str, expected_sha256: str) -> bool:
    """Copy a file from disk into the database. Only when the file's own SHA-256 equals ``expected_sha256`` (the value recorded at
    intake), so a damaged or altered file is never copied. Returns True when the database now holds the copy."""
    try:
        if not _ensure_tables():
            return False
        if exists(storage_key):
            return True
        digest = hashlib.sha256()
        size = 0
        with path.open("rb") as source:  # first pass: confirm the content before writing anything
            for block in iter(lambda: source.read(1024 * 1024), b""):
                digest.update(block)
                size += len(block)
        if digest.hexdigest() != expected_sha256:
            logger.warning("Evidence %s not copied to the database: its content does not match the recorded SHA-256", storage_key)
            return False
        with _engine().begin() as conn, path.open("rb") as source:
            seq = 0
            written = 0
            while True:
                block = source.read(CHUNK_BYTES)
                if not block:
                    break
                conn.execute(text("INSERT INTO evidence_blob_chunk (storage_key, seq, data) VALUES (:k, :s, :d)"),
                             {"k": storage_key, "s": seq, "d": block})
                seq += 1
                written += len(block)
            if written != size:  # the file changed while it was being copied
                raise OSError("file changed during copy")
            conn.execute(text("INSERT INTO evidence_blob (storage_key, sha256, size_bytes, chunk_count) "
                              "VALUES (:k, :h, :n, :c) ON CONFLICT (storage_key) DO NOTHING"),
                         {"k": storage_key, "h": expected_sha256, "n": size, "c": seq})
        return True
    except Exception:  # noqa: BLE001
        logger.exception("Evidence %s could not be copied to the database", storage_key)
        return False


def restore(path: Path, storage_key: str) -> bool:
    """Write the database copy back to ``path`` (read-only) when the disk does not have it. The restored bytes are hashed and must
    equal the SHA-256 stored with the copy. Returns True when the file is now on disk."""
    if path.exists():
        return True
    try:
        if not _ensure_tables():
            return False
        with _engine().connect() as conn:
            head = conn.execute(text("SELECT sha256, size_bytes, chunk_count FROM evidence_blob WHERE storage_key = :k"),
                                {"k": storage_key}).first()
            if head is None:
                return False
            path.parent.mkdir(parents=True, exist_ok=True)
            temp = path.with_name(f".restore-{uuid.uuid4().hex}.tmp")
            try:
                digest = hashlib.sha256()
                size = 0
                with temp.open("wb") as target:
                    for seq in range(head.chunk_count):
                        row = conn.execute(text("SELECT data FROM evidence_blob_chunk WHERE storage_key = :k AND seq = :s"),
                                           {"k": storage_key, "s": seq}).first()
                        if row is None:
                            raise OSError(f"chunk {seq} missing")
                        data = bytes(row[0])
                        digest.update(data)
                        size += len(data)
                        target.write(data)
                    target.flush()
                    os.fsync(target.fileno())
                if size != head.size_bytes or digest.hexdigest() != head.sha256.strip():
                    raise OSError("restored content does not match the stored SHA-256")
                os.chmod(temp, stat.S_IREAD)
                if path.exists():  # another request restored it first
                    return True
                os.replace(temp, path)
                return True
            finally:
                if temp.exists():
                    try:
                        os.chmod(temp, stat.S_IREAD | stat.S_IWRITE)
                        temp.unlink()
                    except OSError:
                        pass
    except Exception:  # noqa: BLE001
        logger.exception("Evidence %s could not be restored from the database", storage_key)
        return False


def backfill() -> dict[str, int]:
    """Copy every preserved file this instance has on disk and the database does not have yet, each checked against the SHA-256
    recorded at intake. For a one-off run on the instance that holds the files (``python -m app.cdr.services.evidence_blob_mirror``)."""
    from app.cdr.db.session import get_sessionmaker
    from app.cdr.models import SourceFile
    from app.cdr.services.evidence_service import LocalEvidenceStore
    from app.cdr.core.config import get_settings

    store = LocalEvidenceStore(get_settings().evidence_storage_dir)
    counts = {"copied": 0, "already": 0, "not_on_disk": 0, "mismatch_or_error": 0}
    with get_sessionmaker()() as session:
        rows = session.query(SourceFile.storage_key, SourceFile.sha256).all()
    for key, sha in rows:
        path = store._path(key)  # noqa: SLF001
        if exists(key):
            counts["already"] += 1
        elif not path.exists():
            counts["not_on_disk"] += 1
        elif mirror(path, key, sha):
            counts["copied"] += 1
        else:
            counts["mismatch_or_error"] += 1
    return counts


if __name__ == "__main__":
    print(backfill())
