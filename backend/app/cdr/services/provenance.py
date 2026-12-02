"""C-06: record provenance, custody events and verification status of one record (read-only).

``GET /cases/{case_id}/records/{record_id}/custody``. Order of work (fail closed at each step):

1. ``CallerContext.for_case`` - needs ALLOW decisions (authorization AND case access) for exactly
   this case; nothing is read before that (the route guard has already checked them too);
2. the record's source file, row number and record reference (custody source, case-bound query);
3. the evidence metadata of that file (case-bound query);
4. the custody events of that file, all pages (case-bound queries), at most ``MAX_PAGES``;
5. the verification status computed from what was read.

Nothing is reconstructed: an event that is not in D1's custody chain is not shown; an unavailable
source is an error (HTTP 503), never an empty or "unverified" answer.

Verification status (``verification.status``), most severe first:

* ``failed``           the chain holds an ``integrity_failed`` event, or an observed SHA-256 differs
                       from the recorded one;
* ``chain_broken``     sequence numbers are not 1..n without gaps, or an event does not link to the
                       hash of its predecessor;
* ``incomplete``       the history could not be read completely (page limit) or is empty - nothing
                       is claimed;
* ``unverified``       the chain links, but no ``integrity_verified`` event exists;
* ``verified``         the chain links, every observed SHA-256 equals the recorded one, and the last
                       integrity event is ``integrity_verified``;
* ``evidence_missing`` the record names a source file that has no metadata in this case.

``hash_recomputed`` is always ``false``: D1's ``event_hash`` covers fields D1 does not expose
(raw ``details``), so D3 checks linkage and observed hashes, and does not re-derive D1's hash.
"""

from __future__ import annotations

from typing import Any

from app.cdr.domain.hashing import hashes_equal
from app.cdr.integrations.models import EventFilter, EventView
from app.cdr.integrations.sources import CallerContext, PageRequest, SourceNotFound
from app.cdr.security.context import SecurityContext
from app.cdr.security.operations import ProtectedOperation

PAGE_LIMIT = 200
MAX_PAGES = 10
VERIFICATION_STATUSES = (
    "verified", "unverified", "failed", "chain_broken", "incomplete", "evidence_missing",
)  # fmt: skip
_CHAIN_KEYS = frozenset(
    {
        "sequence_number",
        "event_hash",
        "previous_event_hash",
        "sha256_observed",
        "actor_type",
        "outcome",
    }
)


def _event_row(view: EventView) -> dict[str, Any]:
    d = dict(view.details or {})
    return {
        "event_id": str(view.event_id),
        "sequence_number": d.get("sequence_number"),
        "event_type": view.event_type,
        "occurred_at": view.occurred_at.isoformat(),
        "source_module": view.source_module,
        "actor": view.actor,
        "actor_type": d.get("actor_type"),
        "outcome": d.get("outcome"),
        "sha256_observed": d.get("sha256_observed"),
        "event_hash": d.get("event_hash"),
        "previous_event_hash": d.get("previous_event_hash"),
        "details": {k: v for k, v in d.items() if k not in _CHAIN_KEYS},
    }


def _order(events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return sorted(events, key=lambda e: (e["sequence_number"] is None, e["sequence_number"] or 0))


def verify_chain(
    events: list[dict[str, Any]], recorded_sha256: str | None, *, complete: bool
) -> dict[str, Any]:
    """Pure function: verification status of a list of custody event rows."""
    ordered = _order(events)
    numbers = [e["sequence_number"] for e in ordered]
    contiguous = numbers == list(range(1, len(ordered) + 1))
    linked = contiguous and bool(ordered)
    if linked:
        previous = None
        for e in ordered:
            if e["previous_event_hash"] != previous or not e["event_hash"]:
                linked = False
                break
            previous = e["event_hash"]
    observed = [e["sha256_observed"] for e in ordered if e["sha256_observed"]]
    matches = bool(recorded_sha256) and all(hashes_equal(o, recorded_sha256) for o in observed)
    integrity = [
        e
        for e in ordered
        if e["event_type"] in ("intake.integrity_verified", "intake.integrity_failed")
    ]
    last = integrity[-1]["event_type"].split(".", 1)[1] if integrity else None
    any_failed = any(e["event_type"] == "intake.integrity_failed" for e in ordered)

    if any_failed or (observed and not matches):
        status = "failed"
    elif not ordered:
        status = "incomplete"
    elif not linked:
        status = "chain_broken"
    elif not complete:
        status = "incomplete"
    elif last == "integrity_verified" and observed:
        status = "verified"
    else:
        status = "unverified"
    return {
        "status": status,
        "chain_linked": linked,
        "observed_hashes_match_recorded": (matches if observed else None),
        "last_integrity_event": last,
        "hash_recomputed": False,
        "event_count": len(ordered),
    }


class ProvenanceService:
    def __init__(self, runtime) -> None:
        self._gateway = runtime.gateway

    def custody_trace(self, ctx: SecurityContext, case_id: str, record_id: str) -> dict[str, Any]:
        caller = CallerContext.for_case(ctx, ProtectedOperation.CUSTODY_READ, case_id)
        prov = self._gateway.record_provenance(caller, record_id)
        evidence_id = prov.get("evidence_id")
        record = {
            "record_id": prov["record_id"],
            "source_record_ref": prov.get("source_record_ref"),
        }
        source_file: dict[str, Any] = {
            "evidence_id": evidence_id,
            "file_name": prov.get("source_file_name"),
            "row_number": prov.get("source_row_number"),
        }
        if evidence_id is None:
            return self._missing(record, source_file)
        try:
            meta = self._gateway.evidence_meta(caller, evidence_id)
        except SourceNotFound:
            return self._missing(record, source_file)
        source_file.update(
            recorded_sha256=meta.recorded_sha256,
            hash_algorithm=meta.hash_algorithm,
            size_bytes=meta.size_bytes,
            received_at=meta.received_at.isoformat(),
            media_type=meta.media_type,
        )
        views: list[EventView] = []
        cursor = None
        complete = False
        for _ in range(MAX_PAGES):
            page = self._gateway.custody_history(
                caller, evidence_id, EventFilter(), PageRequest(limit=PAGE_LIMIT, cursor=cursor)
            )
            views.extend(page.items)
            cursor = page.next_cursor
            if cursor is None:
                complete = True
                break
        rows = _order([_event_row(v) for v in views])
        return {
            "record": record,
            "source_file": source_file,
            "custody": {"events": rows, "complete": complete, "source_module": "D1"},
            "verification": verify_chain(rows, meta.recorded_sha256, complete=complete),
        }

    @staticmethod
    def _missing(record: dict, source_file: dict) -> dict[str, Any]:
        return {
            "record": record,
            "source_file": source_file,
            "custody": {"events": [], "complete": True, "source_module": "D1"},
            "verification": {
                "status": "evidence_missing",
                "chain_linked": False,
                "observed_hashes_match_recorded": None,
                "last_integrity_event": None,
                "hash_recomputed": False,
                "event_count": 0,
            },
        }
