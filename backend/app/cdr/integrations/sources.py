"""Data ports of Phase 0 Step 8 (all contracts PROPOSED).

* ``CdrRecordSource``  - CDR records (C-01, Developer 1)
* ``EvidenceSource``   - evidence metadata and read-only byte stream (C-04, Developer 1)
* ``FindingSource``    - analysis findings (C-07, Developer 2)
* ``AuditQuery``       - read access to the shared audit store (C-05, owner to be decided)
* ``CustodyQuery``     - read access to the shared custody store (C-06, owner to be decided)
* ``Notifier``         - notifications (C-12, platform)

None of these contracts is agreed. Only DEV-ONLY SAMPLE adapters exist (``dev_only/``);
the production adapter keys are PROPOSED, so selecting them raises ``AdapterNotAvailable``
and every caller fails closed (HTTP 503).

Rules shared by every port (decisions O-1 ... O-11 of the Step 8 plan):

* Every case-bound call carries a ``CallerContext`` that can only be created from a request
  ``SecurityContext`` holding ALLOW decisions for the case (``CallerContext.for_case``).
* Exactly one case per call. ``app.cdr.integrations.gateway`` re-checks every returned item and
  fails the WHOLE call on any foreign case (never partial results).
* Errors carry only a sanitised ``safe_detail`` (no identifiers, file names, URLs).
* Paging uses opaque cursors. Paging consistency (snapshot vs live, decision O-9) is
  **PENDING**: adapters report what they do (``Consistency``); D3 code must not rely on it.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from typing import TYPE_CHECKING, Generic, Protocol, TypeVar, runtime_checkable

from app.cdr.integrations.ports import _sanitise_safe_detail
from app.cdr.security.context import (
    CASE_ID_PATTERN,
    REQUEST_ID_PATTERN,
    SUBJECT_ID_PATTERN,
    SecurityContext,
)
from app.cdr.security.operations import ProtectedOperation, parse_operation

if TYPE_CHECKING:
    from app.cdr.integrations.models import (
        CdrQuery,
        CdrRecord,
        EntitySummary,
        EventFilter,
        EventView,
        EvidenceMeta,
        Finding,
        FindingQuery,
        Notification,
        NotificationReceipt,
    )
    from app.cdr.security.pseudonymisation import IdentifierType

# Hard ceiling for any page, whatever an adapter or a setting says.
MAX_PAGE_LIMIT = 500
MAX_RECORD_IDS_PER_GET = 500
CURSOR_PATTERN = re.compile(r"^[A-Za-z0-9_=-]{1,2048}$")


# --------------------------------------------------------------------------------------
# Errors
# --------------------------------------------------------------------------------------


class SourceError(Exception):
    """Base class for data-port failures. Never means "no data"; never partial results.

    ``safe_detail`` is the only text that may be logged; it is sanitised like Step 7 port
    errors (identifier-like or token-like text is dropped).
    """

    code = "source_error"
    http_status = 503

    def __init__(self, safe_detail: str = "") -> None:
        self.safe_detail = _sanitise_safe_detail(safe_detail)
        super().__init__(self.safe_detail or self.code)


class SourceUnavailable(SourceError):
    """The provider cannot answer now (or its adapter is not available) -> HTTP 503."""

    code = "unavailable"
    http_status = 503


class SourceTimeout(SourceUnavailable):
    """No answer within the time limit -> HTTP 503."""

    code = "timeout"


class SourceNotFound(SourceError):
    """The object does not exist IN THIS CASE (existence is not revealed) -> HTTP 404."""

    code = "not_found"
    http_status = 404


class SourceRejected(SourceError):
    """The provider refused the query (e.g. a filter it does not support) -> HTTP 502."""

    code = "rejected"
    http_status = 502


class SourceContractViolation(SourceError):
    """The provider answered with data that breaks the contract -> HTTP 502.

    Examples: invalid or unknown-major schema, a record of another case, a page larger
    than requested, a stream longer or shorter than declared. The whole call fails.
    """

    code = "contract_violation"
    http_status = 502


class CallerContextError(Exception):
    """A port call was attempted without the required security decisions (-> HTTP 403)."""


class InvalidCursor(ValueError):
    """A paging cursor is malformed, tampered with, or belongs to another query (-> 400)."""


# --------------------------------------------------------------------------------------
# Caller context (who asks, for which case, under which decision)
# --------------------------------------------------------------------------------------

_ISSUED = object()


@dataclass(frozen=True)
class CallerContext:
    """Facts forwarded to a provider with every case-bound call.

    Built ONLY by ``CallerContext.for_case`` from a request ``SecurityContext`` that holds
    an ALLOW authorization decision for ``operation`` on exactly this case AND an ALLOW
    case-access decision for it. It never comes from client input. Production adapters
    forward it so that the providing module can apply its own checks (C-16, PROPOSED).
    """

    case_id: str
    subject_id: str
    principal_kind: str
    operation: str
    request_id: str | None = None
    decision_id: str | None = None
    on_behalf_of: str | None = None
    _issued: object = field(default=None, repr=False, compare=False)

    def __post_init__(self) -> None:
        if self._issued is not _ISSUED:
            raise CallerContextError("CallerContext must be created with for_case()")
        if not CASE_ID_PATTERN.fullmatch(self.case_id or ""):
            raise CallerContextError("case_id is invalid")
        if not SUBJECT_ID_PATTERN.fullmatch(self.subject_id or ""):
            raise CallerContextError("subject_id is invalid")
        if self.request_id is not None and not REQUEST_ID_PATTERN.fullmatch(self.request_id):
            raise CallerContextError("request_id is invalid")

    @classmethod
    def for_case(
        cls, ctx: SecurityContext, operation: ProtectedOperation | str, case_id: str
    ) -> CallerContext:
        if not isinstance(ctx, SecurityContext):
            raise CallerContextError("a SecurityContext is required")
        op = parse_operation(operation)
        if not ctx.allowed(op, case_id):
            raise CallerContextError("no ALLOW decision for this operation and case")
        if not any(
            d.kind == "case_access" and d.allowed and d.case_id == case_id for d in ctx.decisions
        ):
            raise CallerContextError("no ALLOW case-access decision for this case")
        decision_id = next(
            (
                d.decision_id
                for d in reversed(ctx.decisions)
                if d.kind == "authorization"
                and d.allowed
                and d.subject == op.value
                and d.case_id == case_id
            ),
            None,
        )
        principal = ctx.principal
        return cls(
            case_id=case_id,
            subject_id=principal.subject_id,
            principal_kind=principal.kind.value,
            operation=op.value,
            request_id=ctx.request_id,
            decision_id=decision_id,
            on_behalf_of=principal.on_behalf_of,
            _issued=_ISSUED,
        )


# --------------------------------------------------------------------------------------
# Paging
# --------------------------------------------------------------------------------------


class Consistency(StrEnum):
    """How a provider pages while data changes. Decision O-9 is PENDING: D3 code must work
    with any value and must not assume a snapshot."""

    SNAPSHOT = "snapshot"
    LIVE = "live"
    UNSPECIFIED = "unspecified"


@dataclass(frozen=True)
class PageRequest:
    limit: int
    cursor: str | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.limit, int) or not 1 <= self.limit <= MAX_PAGE_LIMIT:
            raise ValueError(f"limit must be between 1 and {MAX_PAGE_LIMIT}")
        if self.cursor is not None and not CURSOR_PATTERN.fullmatch(self.cursor):
            raise InvalidCursor("cursor is malformed")


T = TypeVar("T")


@dataclass(frozen=True)
class Page(Generic[T]):  # noqa: UP046 - explicit TypeVar keeps the dataclass simple
    items: tuple[T, ...]
    next_cursor: str | None
    consistency: Consistency = Consistency.UNSPECIFIED
    # Unknown provider fields, counted by "<Model>.<field>" (names only, never values; O-8).
    unknown_fields: Mapping[str, int] = field(default_factory=dict)
    # Records excluded / fields dropped by an adapter, counted by reason name only (never
    # values), e.g. "excluded.time_unknown", "dropped.imei" (IB-1, adapter dev1_db_view).
    exclusions: Mapping[str, int] = field(default_factory=dict)


@dataclass(frozen=True)
class SourceCapabilities:
    max_page_size: int
    filters: frozenset[str] = frozenset()
    consistency: Consistency = Consistency.UNSPECIFIED


# --------------------------------------------------------------------------------------
# Ports (Protocols). All PROPOSED.
# --------------------------------------------------------------------------------------


@runtime_checkable
class CdrRecordSource(Protocol):
    """C-01 (Developer 1, PROPOSED). Normalised CDR records of ONE case.

    Contract: return only records of ``caller.case_id``; sort ``query`` results by
    (event_start, record_id); never more than ``page.limit`` items; cursors must not contain
    identifiers or unsalted hashes of them; reject a cursor used with a different query
    (``InvalidCursor``). ``list_entities`` is a D3 PROPOSAL to Developer 1 (decision O-6),
    not an agreed operation.
    """

    def capabilities(self) -> SourceCapabilities: ...

    def query(
        self, caller: CallerContext, query: CdrQuery, page: PageRequest, *, timeout_seconds: float
    ) -> Page[CdrRecord]: ...

    def get(
        self, caller: CallerContext, record_ids: tuple[str, ...], *, timeout_seconds: float
    ) -> tuple[CdrRecord, ...]: ...

    def list_entities(
        self,
        caller: CallerContext,
        kinds: tuple[IdentifierType, ...],
        page: PageRequest,
        *,
        timeout_seconds: float,
    ) -> Page[EntitySummary]: ...


@runtime_checkable
class EvidenceStream(Protocol):
    """Read-only stream of the ORIGINAL evidence bytes (plaintext). Must be closed."""

    size_bytes: int

    def next_chunk(self) -> bytes | None:
        """The next chunk, or ``None`` at the end of the stream."""
        ...

    def close(self) -> None: ...


@runtime_checkable
class EvidenceSource(Protocol):
    """C-04 (Developer 1, PROPOSED). Evidence metadata and a read-only original stream."""

    def get(
        self, caller: CallerContext, evidence_id: str, *, timeout_seconds: float
    ) -> EvidenceMeta: ...

    def open_stream(
        self,
        caller: CallerContext,
        evidence_id: str,
        *,
        chunk_size: int,
        timeout_seconds: float,
    ) -> EvidenceStream: ...


@runtime_checkable
class FindingSource(Protocol):
    """C-07 (Developer 2, PROPOSED). Findings of ONE case, sorted by (created_at, id)."""

    def capabilities(self) -> SourceCapabilities: ...

    def query(
        self,
        caller: CallerContext,
        query: FindingQuery,
        page: PageRequest,
        *,
        timeout_seconds: float,
    ) -> Page[Finding]: ...

    def get(self, caller: CallerContext, finding_id: str, *, timeout_seconds: float) -> Finding: ...


@runtime_checkable
class AuditQuery(Protocol):
    """C-05 query (store owner to be decided, PROPOSED). Audit events of ONE case, sorted by
    (occurred_at, event_id). Unavailable -> raise, never an empty page."""

    def capabilities(self) -> SourceCapabilities: ...

    def query(
        self,
        caller: CallerContext,
        event_filter: EventFilter,
        page: PageRequest,
        *,
        timeout_seconds: float,
    ) -> Page[EventView]: ...


@runtime_checkable
class CustodyQuery(Protocol):
    """C-06 query (store owner to be decided, PROPOSED). Custody history of ONE evidence item
    (``evidence_ref``) or of the whole case (``None``)."""

    def capabilities(self) -> SourceCapabilities: ...

    def history(
        self,
        caller: CallerContext,
        evidence_ref: str | None,
        event_filter: EventFilter,
        page: PageRequest,
        *,
        timeout_seconds: float,
    ) -> Page[EventView]: ...


@runtime_checkable
class Notifier(Protocol):
    """C-12 (platform, PROPOSED). Best-effort notifications, sent only after the related
    transaction has committed (decision O-10). Notifications carry no identifiers."""

    def notify(
        self, notification: Notification, *, timeout_seconds: float
    ) -> NotificationReceipt: ...


PORT_PROTOCOLS: dict[str, type] = {
    "cdr_record_source": CdrRecordSource,
    "evidence_source": EvidenceSource,
    "finding_source": FindingSource,
    "audit_query": AuditQuery,
    "custody_query": CustodyQuery,
    "notifier": Notifier,
}
