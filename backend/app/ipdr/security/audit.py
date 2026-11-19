"""Tamper-evident audit ledger (ARCHITECTURE §7.3, X-03).

    hash = SHA-256( prev_hash_hex  ‖  canonical_json(entry) )        (both UTF-8, hex digest)

``canonical_json`` = ``json.dumps(entry, sort_keys=True, separators=(",", ":"), ensure_ascii=False)``
over exactly these keys: actor_user_id, actor_username, action, target_type, target_ref, case_ref,
justification, client_ip, outcome, details, occurred_at (UTC, ``YYYY-MM-DDTHH:MM:SS.ffffffZ``).
The genesis entry uses 64 zeros as ``prev_hash``.

Appends are serialised with a transaction-level advisory lock and run **inside the caller's
transaction**, so an action and its audit record commit or roll back together. The database
already forbids UPDATE/DELETE/TRUNCATE and forks (UNIQUE prev_hash) (SEC-02); ``verify`` recomputes
the chain and reports the first entry where it breaks. Sequence gaps are normal (rolled-back
transactions consume identity values) and are not breaks: deletions show up as prev_hash mismatches.

Details values are restricted to str, int, bool, None, lists and dicts (no floats), so the JSON
round trip through JSONB is exact.
"""
from __future__ import annotations

import hashlib
import ipaddress
import json
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime, timezone

from sqlalchemy import text
from sqlalchemy.engine import Connection

GENESIS = "0" * 64
LOCK_KEY = 7_302_026_001          # pg_advisory_xact_lock key for ledger appends
KEYS = ("actor_user_id", "actor_username", "action", "target_type", "target_ref", "case_ref", "justification",
        "client_ip", "outcome", "details", "occurred_at")


class AuditError(ValueError):
    pass


@dataclass(frozen=True)
class Actor:
    user_id: int | None
    username: str


SYSTEM = Actor(None, "system")


def _check_details(value, path="details"):
    if isinstance(value, bool) or value is None or isinstance(value, (int, str)):
        return
    if isinstance(value, float):
        raise AuditError(f"{path}: floats are not allowed in audit details (use int or str)")
    if isinstance(value, list):
        for i, v in enumerate(value):
            _check_details(v, f"{path}[{i}]")
        return
    if isinstance(value, dict):
        for k, v in value.items():
            if not isinstance(k, str):
                raise AuditError(f"{path}: keys must be strings")
            _check_details(v, f"{path}.{k}")
        return
    raise AuditError(f"{path}: unsupported type {type(value).__name__}")


def ts(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def canonical(entry: dict) -> str:
    return json.dumps({k: entry[k] for k in KEYS}, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def chain_hash(prev_hash: str, entry: dict) -> str:
    return hashlib.sha256((prev_hash + canonical(entry)).encode("utf-8")).hexdigest()


def append(conn: Connection, actor: Actor, action: str, *, outcome: str = "success", target_type: str | None = None,
           target_ref: str | None = None, case_ref: str | None = None, justification: str | None = None,
           client_ip: str | None = None, details: dict | None = None) -> tuple[int, str]:
    """Append one entry inside the caller's transaction; returns (seq, hash)."""
    details = details or {}
    _check_details(details)
    if client_ip is not None:
        client_ip = str(ipaddress.ip_address(client_ip))
    conn.execute(text("SELECT pg_advisory_xact_lock(:k)"), {"k": LOCK_KEY})
    prev = conn.execute(text("SELECT hash FROM audit_ledger ORDER BY seq DESC LIMIT 1")).scalar() or GENESIS
    occurred = datetime.now(timezone.utc)
    entry = {"actor_user_id": actor.user_id, "actor_username": actor.username[:64], "action": action,
             "target_type": target_type, "target_ref": None if target_ref is None else str(target_ref)[:256],
             "case_ref": case_ref, "justification": justification, "client_ip": client_ip, "outcome": outcome,
             "details": details, "occurred_at": ts(occurred)}
    digest = chain_hash(prev, entry)
    seq = conn.execute(
        text("INSERT INTO audit_ledger (occurred_at, actor_user_id, actor_username, action, target_type, target_ref, "
             "case_ref, justification, client_ip, outcome, details, prev_hash, hash) VALUES (:occurred, :uid, :uname, "
             ":action, :ttype, :tref, :case, :just, CAST(:ip AS inet), :outcome, CAST(:details AS jsonb), :prev, :hash) "
             "RETURNING seq"),
        {"occurred": occurred, "uid": actor.user_id, "uname": entry["actor_username"], "action": action,
         "ttype": target_type, "tref": entry["target_ref"], "case": case_ref, "just": justification, "ip": client_ip,
         "outcome": outcome, "details": json.dumps(details), "prev": prev, "hash": digest},
    ).scalar_one()
    return seq, digest


@dataclass
class VerifyResult:
    valid: bool
    entries: int
    head_hash: str
    first_break: dict | None = None


def entry_from_row(row) -> dict:
    return {"actor_user_id": row.actor_user_id, "actor_username": row.actor_username, "action": row.action,
            "target_type": row.target_type, "target_ref": row.target_ref, "case_ref": row.case_ref,
            "justification": row.justification, "client_ip": None if row.client_ip is None else str(row.client_ip),
            "outcome": row.outcome, "details": row.details, "occurred_at": ts(row.occurred_at)}


def verify_rows(rows: Iterable) -> VerifyResult:
    """Recompute the chain over rows in seq order (attributes as in ``audit_ledger``)."""
    prev, n = GENESIS, 0
    for row in rows:
        n += 1
        if row.prev_hash != prev:
            return VerifyResult(False, n - 1, prev, {"seq": row.seq, "problem": "prev_hash_mismatch",
                                                     "detail": "entry does not link to its predecessor "
                                                               "(an entry was removed, inserted or reordered)"})
        expected = chain_hash(prev, entry_from_row(row))
        if row.hash != expected:
            return VerifyResult(False, n - 1, prev, {"seq": row.seq, "problem": "hash_mismatch",
                                                     "detail": "entry content does not match its hash (altered)"})
        prev = row.hash
    return VerifyResult(True, n, prev)


def verify(conn: Connection) -> VerifyResult:
    rows = conn.execute(text("SELECT * FROM audit_ledger ORDER BY seq")).all()
    return verify_rows(rows)
