"""Audit trail for searches, analytics, graph generation, record access and
exports. Audit writing is fail-closed: if the event cannot be stored the
request fails and no analytical result is returned."""

import logging
from datetime import date, datetime
from typing import Any

import psycopg

from app.cdr.db.audit_store import audit_connection
from app.cdr.repositories import audit_repository
from app.cdr.services import analysis_custody_service
from app.cdr.security.analyst_auth import Analyst

logger = logging.getLogger("cdr.audit")


class AuditActions:
    SEARCH = "cdr.search"
    RECORD_ACCESS = "cdr.record.access"
    EXPORT = "cdr.export"
    GRAPH = "analytics.graph"
    LINKS = "analytics.links"
    FREQUENCY = "analytics.frequency"
    SUMMARY = "analytics.summary"
    TOP_CONTACTS = "analytics.top_contacts"
    COMMON_CONTACTS = "analytics.common_contacts"
    BEHAVIOUR = "analytics.behaviour"
    DEVICES = "analytics.device_associations"
    ANOMALIES = "analytics.communication_anomalies"
    ACCESS_DENIED = "security.access_denied"
    AUDIT_VIEW = "audit.view"
    CASE_LIST = "case.list"
    MERGE = "analytics.merge"
    REPORT_EXPORT = "report.export"
    LABEL_SET = "label.set"
    LABEL_CLEAR = "label.clear"
    LABEL_VIEW = "label.view"


def _plain(value: Any) -> Any:
    """Dates and times become ISO 8601 text, so the parameters can be stored and hashed as JSON."""
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, dict):
        return {k: _plain(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_plain(v) for v in value]
    return value


def _clean(params: dict[str, Any]) -> dict[str, Any]:
    return {k: _plain(v) for k, v in params.items() if v not in (None, "", [], {})}


def record(
    conn: psycopg.Connection,
    analyst: Analyst,
    *,
    case_id: str | None,
    action_type: str,
    resource: str,
    parameters: dict[str, Any] | None = None,
    result_count: int | None = None,
    outcome: str = "success",
) -> None:
    params = _clean(parameters or {})
    with audit_connection(conn) as store:
        insert_event_id = audit_repository.insert_event(
            store,
            analyst_id=analyst.analyst_id,
            auth_mode=analyst.auth_mode,
            case_id=case_id,
            action_type=action_type,
            resource=resource,
            parameters=params,
            result_count=result_count,
            outcome=outcome,
            client_ip=analyst.client_ip,
        )
        # The same action joins the case's chain of custody (hash-linked), in this same transaction.
        analysis_custody_service.append(
            store, case_id=case_id, action_type=action_type, analyst_id=analyst.analyst_id, auth_mode=analyst.auth_mode,
            resource=resource, parameters=params, result_count=result_count, outcome=outcome,
            audit_event_id=insert_event_id,
        )
    logger.info(
        "audit event=%s analyst=%s case=%s action=%s outcome=%s results=%s",
        insert_event_id, analyst.analyst_id, case_id, action_type, outcome, result_count,
    )


def next_report_number(conn: psycopg.Connection, case_id: str | None) -> int:
    """The number of the next analysis report of the case (1, 2, ...): its reports are the ``report.export`` events."""
    if not case_id:
        return 1
    with audit_connection(conn) as store:
        return audit_repository.count_case_actions(store, case_id, AuditActions.REPORT_EXPORT) + 1
