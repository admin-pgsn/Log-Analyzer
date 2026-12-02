"""Analyst labels for phone numbers of a case (suspect / associate / person of interest).

A label is the analyst's own designation, never something the data proves; the graph shows it next to the role observed
in the records. Setting or clearing a label writes the label event and its audit event in ONE transaction, so a change
without an audit record cannot exist (and a failed audit write leaves no label).
"""

from __future__ import annotations

from typing import Any

import psycopg

from app.cdr.db.audit_store import audit_connection
from app.cdr.repositories import audit_repository, label_repository
from app.cdr.repositories.label_repository import LABELS
from app.cdr.security.analyst_auth import Analyst
from app.cdr.services.audit_service import AuditActions
from app.cdr.utils.msisdn import require_canonical

NOTE_MAX = 500


class InvalidLabel(ValueError):
    """The requested label or note is not acceptable (HTTP 422)."""


def _clean_note(note: str | None) -> str | None:
    text = (note or "").strip()
    if len(text) > NOTE_MAX:
        raise InvalidLabel(f"The note is limited to {NOTE_MAX} characters.")
    return text or None


def _view(row: dict[str, Any]) -> dict[str, Any]:
    return {"number": row["number"], "label": row["label"], "note": row.get("note"),
            "set_by": row["set_by"], "set_at": row["occurred_at"]}


def list_labels(conn: psycopg.Connection, case_id: str) -> list[dict[str, Any]]:
    with audit_connection(conn) as store:
        rows = label_repository.current_labels(store, case_id)
    return sorted((_view(r) for r in rows.values()), key=lambda v: v["number"])


def labels_for(conn: psycopg.Connection, case_id: str, numbers: list[str]) -> dict[str, dict[str, Any]]:
    """Current labels of ``numbers`` keyed by number (used by the graph)."""
    with audit_connection(conn) as store:
        rows = label_repository.current_labels(store, case_id, numbers)
    return {n: _view(r) for n, r in rows.items()}


def change_label(
    conn: psycopg.Connection, analyst: Analyst, *, case_id: str, number: str, label: str | None,
    note: str | None, resource: str,
) -> dict[str, Any]:
    """Set (``label`` given) or clear (``label`` None) the label of a number."""
    canonical = require_canonical(number, "The number")  # non-canonical input is refused (422), never guessed
    if label is not None and label not in LABELS:
        raise InvalidLabel("The label must be one of: " + ", ".join(LABELS) + ".")
    note_text = _clean_note(note) if label is not None else None
    action = AuditActions.LABEL_SET if label is not None else AuditActions.LABEL_CLEAR
    with audit_connection(conn) as store:
        row = label_repository.insert_event(
            store, case_id=case_id, number=canonical, label=label, note=note_text,
            set_by=analyst.analyst_id, auth_mode=analyst.auth_mode,
        )
        audit_repository.insert_event(
            store, analyst_id=analyst.analyst_id, auth_mode=analyst.auth_mode, case_id=case_id, action_type=action,
            resource=resource,
            parameters={"number": canonical, "label": label, "has_note": bool(note_text),
                        "label_event_id": row["label_event_id"]},
            result_count=1, outcome="success", client_ip=analyst.client_ip,
        )
    return _view(row)


def label_history(conn: psycopg.Connection, case_id: str, number: str, limit: int = 50) -> list[dict[str, Any]]:
    canonical = require_canonical(number, "The number")
    with audit_connection(conn) as store:
        rows = label_repository.history(store, case_id, canonical, limit)
    return [{"event_id": r["label_event_id"], "number": r["number"], "label": r["label"], "note": r["note"],
             "set_by": r["set_by"], "set_at": r["occurred_at"]} for r in rows]
