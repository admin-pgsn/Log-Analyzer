"""Shared platform event envelope ``cdr.event.v1`` for D1, D2 and D3 (C-05 / C-06, PROPOSED).

One set of fields for every audit and custody event, whichever module wrote it. The three
producers map their native records into it:

* D1 custody event  (``cdr_contract.custody_events_v1``)  -> ``source_module`` ``D1``
* D2 audit event    (shared ``audit_events`` table)         -> ``source_module`` ``D2``
* D3 outbox payload (``d3.event.v0``)                       -> ``source_module`` ``D3``

The envelope never carries identifiers (MSISDN, IMEI, IMSI), search terms, client addresses,
storage keys, file contents, URLs or credentials: ``details`` keeps only short scalar values
under allow-listed key names (``SAFE_DETAIL_KEYS``). Producers that must put more into their own
store keep it there. The reader adapters in this package already return events in the shape
``EventView`` (a superset-compatible view); ``to_envelope`` turns any of them into the envelope.

Status: PROPOSED (OPEN-12, DR-06). The field list is what the three modules are asked to agree on.
"""

from __future__ import annotations

import re
import uuid
from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Annotated, Any, Literal

from pydantic import Field, StringConstraints, field_validator

from app.cdr.integrations.models import D3Model

ENVELOPE_SCHEMA = "cdr.event.v1"
SOURCE_MODULES = ("D1", "D2", "D3")

# The envelope, field by field. Order is the order of the serialised object.
ENVELOPE_FIELDS: tuple[str, ...] = (
    "schema_version",  # always "cdr.event.v1"
    "event_id",  # UUID; unique per event inside its module
    "event_kind",  # "audit" | "custody"
    "event_type",  # dotted lower-case name, e.g. "intake.received", "cdr.search", "file.released"
    "occurred_at",  # ISO 8601, timezone-aware, normalised to UTC
    "source_module",  # "D1" | "D2" | "D3"
    "source_schema",  # schema of the native event, e.g. "c06.v1", "c05.v0", "d3.event.v0"
    "actor",  # subject reference (never a name, number or e-mail address)
    "case_id",  # case the event belongs to; null only for platform-level events
    "target",  # {"type": ..., "id": ...}  what the event is about
    "outcome",  # "success" | "failure" | "denied" | "unknown"
    "request_id",  # correlation id of the request that caused it, or null
    "details",  # small object, allow-listed keys, scalar values only
)

SAFE_DETAIL_KEYS = frozenset(
    {
        "algorithm", "size_bytes", "status", "attempt", "parser", "warnings", "total_rows",
        "accepted_rows", "rejected_rows", "duplicate_rows", "file_format", "format_source",
        "storage_backend", "sequence_number", "event_hash", "previous_event_hash",
        "sha256_observed", "actor_type", "outcome", "auth_mode", "result_count", "parameter_names",
        "result", "reason", "method", "severity", "request_id", "decision_id",
    }
)  # fmt: skip

_SUCCESS = {"success", "ok", "pass", "passed", "verified", "completed", "allowed", "clean"}
_FAILURE = {"failure", "failed", "fail", "error", "mismatch", "rejected", "detected"}
_DENIED = {"denied", "forbidden", "refused"}
_FAILURE_TYPES = re.compile(r"(^|[._])(failed|failure|integrity_failure|verification_failed)$")
_MAX_STRING = 128
_DIGITS = re.compile(r"\d{7,}")
_HEX = re.compile(r"^[0-9a-f]{64}$")
_CORRELATION_KEYS = frozenset({"request_id", "decision_id"})  # opaque ids; may hold digit runs

Outcome = Literal["success", "failure", "denied", "unknown"]


class PlatformEvent(D3Model):
    """The envelope as an object. Built only through ``to_envelope`` (or validated directly)."""

    schema_version: Literal["cdr.event.v1"]
    event_id: uuid.UUID
    event_kind: Literal["audit", "custody"]
    event_type: Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_]*(\.[a-z0-9_]+)+$")]
    occurred_at: datetime
    source_module: Literal["D1", "D2", "D3"]
    source_schema: Annotated[str, StringConstraints(pattern=r"^[a-z0-9]+(\.[a-z0-9]+)*\.v[0-9]+$")]
    actor: Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9][A-Za-z0-9._:@-]{0,63}$")]
    case_id: Annotated[str, StringConstraints(min_length=1, max_length=200)] | None
    target: dict[str, str]
    outcome: Outcome
    request_id: Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9._:-]{1,128}$")] | None
    details: dict[str, Any] = Field(default_factory=dict)

    @field_validator("occurred_at")
    @classmethod
    def _aware_utc(cls, value: datetime) -> datetime:
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("occurred_at must carry a timezone offset")
        return value.astimezone(UTC)

    @field_validator("target")
    @classmethod
    def _target(cls, value: dict[str, str]) -> dict[str, str]:
        if set(value) != {"type", "id"}:
            raise ValueError("target needs exactly 'type' and 'id'")
        if not re.fullmatch(r"[a-z][a-z0-9_]{0,63}", value["type"]):
            raise ValueError("target.type is invalid")
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,63}", value["id"]):
            raise ValueError("target.id is invalid")
        return value

    @field_validator("details")
    @classmethod
    def _details(cls, value: dict[str, Any]) -> dict[str, Any]:
        for key, item in value.items():
            if key not in SAFE_DETAIL_KEYS:
                raise ValueError("details contains a key that is not allowed")
            _check_value(key, item)
        return value

    def as_dict(self) -> dict[str, Any]:
        """The serialised envelope: exactly ``ENVELOPE_FIELDS``, in order."""
        data = self.model_dump(mode="json")
        return {name: data[name] for name in ENVELOPE_FIELDS}


def _check_value(key: str, item: Any) -> None:
    if item is None or isinstance(item, bool | int | float):
        return
    if isinstance(item, str):
        free_text = key not in _CORRELATION_KEYS and not _HEX.fullmatch(item)
        if len(item) > _MAX_STRING or (free_text and _DIGITS.search(item)):
            raise ValueError("details contains a value that is too long or identifier-like")
        return
    if isinstance(item, list | tuple):
        if len(item) > 50:
            raise ValueError("details list is too long")
        for element in item:
            if not isinstance(element, str) or len(element) > 64:
                raise ValueError("details lists hold short strings only")
        return
    raise ValueError("details holds scalar values only")


def _outcome(event_type: str, details: Mapping[str, Any]) -> Outcome:
    for key in ("result", "status", "outcome"):
        raw = details.get(key)
        if isinstance(raw, str):
            low = raw.lower()
            if low in _DENIED:
                return "denied"
            if low in _FAILURE:
                return "failure"
            if low in _SUCCESS:
                return "success"
    if _FAILURE_TYPES.search(event_type):
        return "failure"
    return "unknown" if not details else "success"


def to_envelope(event: Mapping[str, Any]) -> PlatformEvent:
    """Map an event of ``EventView`` shape (what every reader adapter returns) to the envelope.

    Raises ``ValueError`` (pydantic ``ValidationError``) if the event cannot be expressed in it;
    nothing is guessed and nothing is dropped silently except keys outside ``SAFE_DETAIL_KEYS``,
    which are removed (their names are not reported, values never).
    """
    source_module = str(event.get("source_module", "")).upper()
    details_in = event.get("details") or {}
    details = {k: v for k, v in details_in.items() if k in SAFE_DETAIL_KEYS}
    event_type = str(event["event_type"])
    occurred = event["occurred_at"]
    if isinstance(occurred, str):
        occurred = datetime.fromisoformat(occurred)
    target = event["target"]
    if not isinstance(target, Mapping):  # EventView.target is an object with .type/.id
        target = {"type": target.type, "id": target.id}
    request_id = event.get("request_id") or details.get("request_id")
    return PlatformEvent(
        schema_version=ENVELOPE_SCHEMA,
        event_id=event["event_id"]
        if isinstance(event["event_id"], uuid.UUID)
        else uuid.UUID(str(event["event_id"])),
        event_kind=event["event_kind"],
        event_type=event_type,
        occurred_at=occurred,
        source_module=source_module,  # type: ignore[arg-type]
        source_schema=str(event["schema_version"]),
        actor=str(event["actor"]),
        case_id=event.get("case_id"),
        target={"type": str(target["type"]), "id": str(target["id"])},
        outcome=_outcome(event_type, details),
        request_id=request_id if isinstance(request_id, str) else None,
        details=details,
    )


def from_d3_outbox_payload(
    payload: Mapping[str, Any], *, event_id: uuid.UUID, kind: str
) -> PlatformEvent:
    """D3's own outbox payload (``d3.event.v0``) in the same envelope (source_module ``D3``)."""
    if payload.get("schema") != "d3.event.v0":
        raise ValueError("not a d3.event.v0 payload")
    details = dict(payload.get("details") or {})
    return to_envelope(
        {
            "schema_version": "d3.event.v0",
            "event_id": event_id,
            "event_kind": kind,
            "event_type": payload["event_type"],
            "occurred_at": payload["occurred_at"],
            "source_module": payload.get("source_module", "D3"),
            "actor": payload["actor"],
            "case_id": payload.get("case_id"),
            "target": payload["target"],
            "details": details,
        }
    )
