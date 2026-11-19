"""Record fingerprints and duplicate lookup (provisional rules, #11 / #28).

Fingerprint = SHA-256 over the normalized call content: every normalized contract
field except `record_id` (an identifier that may differ between exports of the same
call) and the system-assigned provenance fields. Duplicates are looked up within the
same case. Default action `skipped` (only the first occurrence is stored);
DUPLICATE_RECORD_ACTION=flagged also stores repeats, linked to the first.

Database-level guard: record_identities has PRIMARY KEY (case_id, record_fingerprint).
`claim_identities` inserts with ON CONFLICT DO NOTHING, so of two concurrent transactions
claiming the same fingerprint exactly one succeeds; the other waits on the key, then sees the
conflict and treats the row as a duplicate. Filenames and file hashes play no part here, so
renamed, reordered or partially overlapping files are handled row by row.
"""

import uuid
from collections.abc import Iterable, Mapping
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from app.cdr.models import RecordIdentity
from app.cdr.security.hashing import sha256_json

FINGERPRINT_FIELDS = (
    "a_party", "b_party", "timestamp", "duration_seconds", "call_type",
    "imei", "imsi", "tower_id", "lac", "operator", "network_type",
)
FINGERPRINT_VERSION = 1


def fingerprint(normalized: dict[str, object]) -> str:
    payload: dict[str, object] = {"v": FINGERPRINT_VERSION}
    for name in FINGERPRINT_FIELDS:
        value = normalized.get(name)
        payload[name] = value.isoformat() if isinstance(value, datetime) else value
    return sha256_json(payload)


def claim_identities(session: Session, case_id: str, import_id: uuid.UUID,
                     new_ids: Mapping[str, uuid.UUID]) -> set[str]:
    """Claim fingerprints for this case; returns those claimed by THIS transaction.
    `new_ids` maps fingerprint → id of the record about to be inserted."""
    if not new_ids:
        return set()
    stmt = (pg_insert(RecordIdentity)
            .values([{"case_id": case_id, "record_fingerprint": fp, "cdr_record_id": rid,
                      "import_id": import_id} for fp, rid in new_ids.items()])
            .on_conflict_do_nothing(index_elements=["case_id", "record_fingerprint"])
            .returning(RecordIdentity.record_fingerprint))
    return set(session.scalars(stmt))


def stored_identities(session: Session, case_id: str, fingerprints: Iterable[str]) -> dict[str, uuid.UUID]:
    """First stored record for fingerprints already claimed in the case."""
    wanted = list(set(fingerprints))
    if not wanted:
        return {}
    rows = session.execute(
        select(RecordIdentity.record_fingerprint, RecordIdentity.cdr_record_id)
        .where(RecordIdentity.case_id == case_id, RecordIdentity.record_fingerprint.in_(wanted))
    ).all()
    return dict(rows)
