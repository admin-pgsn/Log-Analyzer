"""Fail-closed access to the Step 8 data ports (all contracts PROPOSED).

Every call through ``IntegrationGateway``:

1. requires a ``CallerContext`` (built only from an allowed Step 7 ``SecurityContext``);
2. loads the adapter lazily; an unavailable adapter (PROPOSED production key, refused
   DEV-ONLY adapter, wrong type) becomes ``SourceUnavailable`` -> HTTP 503;
3. runs with ``D3_SOURCE_CALL_TIMEOUT_SECONDS`` (decision O-7);
4. re-validates every returned item with the PROPOSED models (unknown fields ignored but
   counted, unknown major schema rejected - decision O-8);
5. checks that EVERY item belongs to the caller's case; one foreign item fails the whole
   call (mandatory condition 1 - never partial results);
6. binds paging cursors to the query (``CursorCodec``). Paging consistency is PENDING
   (decision O-9): the provider's value is passed through and never relied upon here.
"""

from __future__ import annotations

import hashlib
import logging
import re
import threading
import uuid
from collections.abc import Iterator, Mapping
from typing import Any

from app.cdr.core.location_config import Settings
from app.cdr.integrations.calls import CursorCodec, call_source, call_with_limit
from app.cdr.integrations.models import (
    CdrQuery,
    CdrRecord,
    D3Model,
    EntitySummary,
    EventFilter,
    EventView,
    EvidenceMeta,
    Finding,
    FindingQuery,
    Notification,
    NotificationReceipt,
    ProviderModel,
    parse_items,
    query_fingerprint_material,
)
from app.cdr.integrations.sources import (
    MAX_RECORD_IDS_PER_GET,
    PORT_PROTOCOLS,
    CallerContext,
    CallerContextError,
    EvidenceStream,
    Page,
    PageRequest,
    SourceContractViolation,
    SourceError,
    SourceNotFound,
    SourceUnavailable,
)
from app.cdr.schemas.validators import check_time_range
from app.cdr.security.pseudonymisation import IdentifierType

logger = logging.getLogger("d3.integrations")

# Exclusion / drop / missing reason names returned by adapters (IB-1, IB-2): fixed names,
# never values.
EXCLUSION_REASON = re.compile(
    r"^(excluded|dropped|missing)\.[a-z][a-z0-9_]{0,62}(\.[a-z][a-z0-9_]{0,62})?$"
)


def _checked_exclusions(raw: object) -> dict[str, int]:
    """Reason-name counts only; anything else is a contract violation (no value echo)."""
    if not isinstance(raw, Mapping):
        raise SourceContractViolation("provider returned invalid exclusion counts")
    checked: dict[str, int] = {}
    for key, count in raw.items():
        if not isinstance(key, str) or not EXCLUSION_REASON.fullmatch(key):
            raise SourceContractViolation("provider returned an invalid exclusion reason")
        if not isinstance(count, int) or isinstance(count, bool) or count < 0:
            raise SourceContractViolation("provider returned an invalid exclusion count")
        if count:
            checked[key] = count
    return {key: checked[key] for key in sorted(checked)}


MAX_CHUNK_BYTES = 16 * 1024 * 1024


def _redump(item: Any) -> Any:
    """Plain data of a returned item, so it is validated again (never trusted as built)."""
    if isinstance(item, ProviderModel):
        return item.model_dump(mode="json")
    return item


class EvidenceReader:
    """Reads an evidence stream chunk by chunk with a per-chunk time limit.

    Counts bytes and computes SHA-256 of the ORIGINAL bytes as they pass. A stream longer or
    shorter than its declared size is a contract violation. Always close it (context manager).
    Comparing the hash with the recorded one is the job of D3-13, not of this class.
    """

    def __init__(self, meta: EvidenceMeta, stream: EvidenceStream, chunk_timeout: float) -> None:
        self.meta = meta
        self._stream = stream
        self._timeout = chunk_timeout
        self._hash = hashlib.sha256()
        self.bytes_read = 0
        self.complete = False
        self._closed = False

    def __enter__(self) -> EvidenceReader:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def iter_chunks(self) -> Iterator[bytes]:
        try:
            while True:
                chunk = call_with_limit(self._stream.next_chunk, self._timeout)
                if chunk is None:
                    break
                if not isinstance(chunk, bytes | bytearray) or len(chunk) > MAX_CHUNK_BYTES:
                    raise SourceContractViolation("stream returned an invalid chunk")
                self.bytes_read += len(chunk)
                if self.bytes_read > self.meta.size_bytes:
                    raise SourceContractViolation("stream is longer than declared")
                self._hash.update(chunk)
                yield bytes(chunk)
            if self.bytes_read != self.meta.size_bytes:
                raise SourceContractViolation("stream is shorter than declared")
            self.complete = True
        except BaseException:
            self.close()
            raise

    def sha256_hex(self) -> str:
        if not self.complete:
            raise SourceContractViolation("stream was not read completely")
        return self._hash.hexdigest()

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        try:
            self._stream.close()
        except Exception as exc:  # noqa: BLE001 - closing must not mask the real outcome
            logger.warning("evidence stream close failed (%s)", type(exc).__name__)


class IntegrationGateway:
    """Holds the data-port adapters of one application and enforces the shared rules."""

    def __init__(
        self,
        settings: Settings,
        *,
        adapters: dict[str, Any] | None = None,
        key_provider: Any = None,
    ) -> None:
        self.settings = settings
        self._adapters: dict[str, Any] = dict(adapters or {})
        self._key_provider = key_provider
        self._lock = threading.Lock()

    # ------------------------------------------------------------------ infrastructure
    @property
    def timeout(self) -> float:
        return self.settings.source_call_timeout_seconds

    def _adapter(self, port: str) -> Any:
        with self._lock:
            adapter = self._adapters.get(port)
            if adapter is None:
                from app.cdr.integrations.loader import load_adapter

                try:
                    adapter = load_adapter(port, self.settings)
                except Exception as exc:  # noqa: BLE001 - unavailable adapter fails closed
                    logger.warning("data port %s unavailable (%s)", port, type(exc).__name__)
                    raise SourceUnavailable(f"{port} adapter not available") from None
                self._adapters[port] = adapter
        if not isinstance(adapter, PORT_PROTOCOLS[port]):
            raise SourceUnavailable(f"{port} adapter has the wrong type")
        return adapter

    def _codec(self) -> CursorCodec:
        with self._lock:
            if self._key_provider is None:
                from app.cdr.integrations.loader import load_adapter

                try:
                    self._key_provider = load_adapter("key_provider", self.settings)
                except Exception as exc:  # noqa: BLE001
                    logger.warning("key provider unavailable for cursors (%s)", type(exc).__name__)
                    raise SourceUnavailable("paging cursors unavailable") from None
        return CursorCodec(self._key_provider)

    @staticmethod
    def _require_caller(caller: object) -> CallerContext:
        if not isinstance(caller, CallerContext):
            raise CallerContextError("a CallerContext is required")
        return caller

    def _provider_page(self, page: PageRequest, material: bytes) -> PageRequest:
        if not isinstance(page, PageRequest):
            raise ValueError("a PageRequest is required")
        limit = min(page.limit, self.settings.max_page_size)
        if page.cursor is None:
            return PageRequest(limit=limit)
        return PageRequest(limit=limit, cursor=self._codec().decode(page.cursor, material))

    @staticmethod
    def _log_unknown(port: str, unknown: dict[str, int]) -> None:
        if unknown:
            # Names only (validated safe pattern), never values - decision O-8.
            logger.warning(
                "data port %s returned %d unknown field(s): %s",
                port,
                sum(unknown.values()),
                ", ".join(sorted(unknown)),
            )

    def _check_page(
        self,
        port: str,
        result: object,
        model: type[ProviderModel],
        caller: CallerContext,
        page: PageRequest,
        material: bytes,
    ) -> Page[Any]:
        if not isinstance(result, Page):
            raise SourceContractViolation("provider did not return a page")
        if len(result.items) > min(page.limit, self.settings.max_page_size):
            raise SourceContractViolation("provider returned more items than requested")
        items, unknown = parse_items(model, (_redump(i) for i in result.items))
        for key, count in dict(result.unknown_fields or {}).items():
            unknown[key] = unknown.get(key, 0) + int(count)
        self._require_case(items, caller)
        self._log_unknown(port, unknown)
        next_cursor = None
        if result.next_cursor is not None:
            if not result.items:
                raise SourceContractViolation("empty page with a next cursor")
            next_cursor = self._codec().encode(material, result.next_cursor)
        return Page(
            items=items,
            next_cursor=next_cursor,
            consistency=result.consistency,
            unknown_fields=unknown,
            exclusions=_checked_exclusions(result.exclusions),
        )

    @staticmethod
    def _require_case(items: tuple[Any, ...], caller: CallerContext) -> None:
        """Mandatory condition 1: one item of another case fails the WHOLE call."""
        for item in items:
            if getattr(item, "case_id", None) != caller.case_id:
                logger.error("data port returned an item of another case; call refused")
                raise SourceContractViolation("provider returned data of another case")

    @staticmethod
    def _material(query: D3Model, caller: CallerContext, extra: str = "") -> bytes:
        return (
            query_fingerprint_material(query)
            + b"\x00"
            + caller.case_id.encode("ascii")
            + b"\x00"
            + extra.encode("utf-8")
        )

    # ------------------------------------------------------------------ C-01
    def cdr_query(
        self, caller: CallerContext, query: CdrQuery, page: PageRequest
    ) -> Page[CdrRecord]:
        caller = self._require_caller(caller)
        if not isinstance(query, CdrQuery):
            raise ValueError("a CdrQuery is required")
        check_time_range(
            query.time_from, query.time_to, max_days=self.settings.max_query_range_days
        )
        material = self._material(query, caller, "cdr.query")
        adapter = self._adapter("cdr_record_source")
        result = call_source(
            adapter.query, self.timeout, caller, query, self._provider_page(page, material)
        )
        checked = self._check_page("cdr_record_source", result, CdrRecord, caller, page, material)
        if not query.include_unknown_attribution and any(
            r.cell_attribution.party_role == "unknown" for r in checked.items
        ):
            raise SourceContractViolation("provider ignored include_unknown_attribution")
        return checked

    def cdr_get(self, caller: CallerContext, record_ids: tuple[str, ...]) -> tuple[CdrRecord, ...]:
        caller = self._require_caller(caller)
        requested = tuple(record_ids)
        if not 1 <= len(requested) <= MAX_RECORD_IDS_PER_GET:
            raise ValueError(f"between 1 and {MAX_RECORD_IDS_PER_GET} record ids are allowed")
        adapter = self._adapter("cdr_record_source")
        result = call_source(adapter.get, self.timeout, caller, requested)
        if not isinstance(result, tuple | list):
            raise SourceContractViolation("provider did not return a list of records")
        items, unknown = parse_items(CdrRecord, (_redump(i) for i in result))
        self._require_case(items, caller)
        ids = [r.record_id for r in items]
        if len(ids) != len(set(ids)) or not set(ids) <= set(requested):
            raise SourceContractViolation("provider returned records that were not requested")
        self._log_unknown("cdr_record_source", unknown)
        return items

    def cdr_entities(
        self, caller: CallerContext, kinds: tuple[IdentifierType, ...], page: PageRequest
    ) -> Page[EntitySummary]:
        """``list_entities`` is a D3 PROPOSAL to Developer 1 (O-6), not an agreed contract."""
        caller = self._require_caller(caller)
        kinds = tuple(IdentifierType(k) for k in kinds)
        if not kinds:
            raise ValueError("at least one identifier kind is required")
        material = (
            b"entities\x00" + caller.case_id.encode("ascii") + b"\x00" + ",".join(kinds).encode()
        )
        adapter = self._adapter("cdr_record_source")
        result = call_source(
            adapter.list_entities, self.timeout, caller, kinds, self._provider_page(page, material)
        )
        checked = self._check_page(
            "cdr_record_source", result, EntitySummary, caller, page, material
        )
        if any(e.kind not in kinds for e in checked.items):
            raise SourceContractViolation("provider returned entities of another kind")
        return checked

    # ------------------------------------------------------------------ C-04
    def evidence_meta(self, caller: CallerContext, evidence_id: str) -> EvidenceMeta:
        caller = self._require_caller(caller)
        adapter = self._adapter("evidence_source")
        result = call_source(adapter.get, self.timeout, caller, evidence_id)
        if result is None:
            raise SourceNotFound()
        (meta,), unknown = parse_items(EvidenceMeta, [_redump(result)])
        self._require_case((meta,), caller)
        if meta.evidence_id != evidence_id:
            raise SourceContractViolation("provider returned another evidence item")
        self._log_unknown("evidence_source", unknown)
        return meta

    def open_evidence(self, caller: CallerContext, evidence_id: str) -> EvidenceReader:
        """Metadata first (case check), then the read-only stream of the original bytes."""
        meta = self.evidence_meta(caller, evidence_id)
        adapter = self._adapter("evidence_source")
        stream = call_source(
            adapter.open_stream,
            self.timeout,
            caller,
            evidence_id,
            chunk_size=self.settings.file_chunk_bytes,
        )
        if not isinstance(stream, EvidenceStream):
            raise SourceContractViolation("provider did not return a stream")
        reader = EvidenceReader(meta, stream, self.settings.evidence_chunk_timeout_seconds)
        if stream.size_bytes != meta.size_bytes:
            reader.close()
            raise SourceContractViolation("stream size differs from the evidence metadata")
        return reader

    # ------------------------------------------------------------------ C-07
    def finding_query(
        self, caller: CallerContext, query: FindingQuery, page: PageRequest
    ) -> Page[Finding]:
        caller = self._require_caller(caller)
        if not isinstance(query, FindingQuery):
            raise ValueError("a FindingQuery is required")
        material = self._material(query, caller, "finding.query")
        adapter = self._adapter("finding_source")
        result = call_source(
            adapter.query, self.timeout, caller, query, self._provider_page(page, material)
        )
        return self._check_page("finding_source", result, Finding, caller, page, material)

    def finding_get(self, caller: CallerContext, finding_id: str) -> Finding:
        caller = self._require_caller(caller)
        adapter = self._adapter("finding_source")
        result = call_source(adapter.get, self.timeout, caller, finding_id)
        if result is None:
            raise SourceNotFound()
        (finding,), unknown = parse_items(Finding, [_redump(result)])
        self._require_case((finding,), caller)
        if finding.finding_id != finding_id:
            raise SourceContractViolation("provider returned another finding")
        self._log_unknown("finding_source", unknown)
        return finding

    # ------------------------------------------------------------------ C-05 / C-06
    def audit_query(
        self, caller: CallerContext, event_filter: EventFilter, page: PageRequest
    ) -> Page[EventView]:
        caller = self._require_caller(caller)
        if not isinstance(event_filter, EventFilter):
            raise ValueError("an EventFilter is required")
        material = self._material(event_filter, caller, "audit.query")
        adapter = self._adapter("audit_query")
        result = call_source(
            adapter.query, self.timeout, caller, event_filter, self._provider_page(page, material)
        )
        checked = self._check_page("audit_query", result, EventView, caller, page, material)
        if any(e.event_kind != "audit" for e in checked.items):
            raise SourceContractViolation("audit query returned non-audit events")
        return checked

    def custody_history(
        self,
        caller: CallerContext,
        evidence_ref: str | None,
        event_filter: EventFilter,
        page: PageRequest,
    ) -> Page[EventView]:
        caller = self._require_caller(caller)
        if not isinstance(event_filter, EventFilter):
            raise ValueError("an EventFilter is required")
        material = self._material(event_filter, caller, f"custody:{evidence_ref or ''}")
        adapter = self._adapter("custody_query")
        result = call_source(
            adapter.history,
            self.timeout,
            caller,
            evidence_ref,
            event_filter,
            self._provider_page(page, material),
        )
        checked = self._check_page("custody_query", result, EventView, caller, page, material)
        for event in checked.items:
            if event.event_kind != "custody":
                raise SourceContractViolation("custody query returned non-custody events")
            if evidence_ref is not None and event.target.id != evidence_ref:
                raise SourceContractViolation("custody history of another evidence item")
        return checked

    def record_provenance(self, caller: CallerContext, record_id: str) -> dict[str, Any]:
        """Source file, row number and record reference of one record of the caller's case.

        Read through the custody source (``custody_query`` adapter method ``record_provenance``);
        an adapter without it, an unavailable source or any contract breach fails closed.
        Raises ``SourceNotFound`` when the record is not in this case.
        """
        caller = self._require_caller(caller)
        try:
            record_id = str(uuid.UUID(str(record_id)))
        except ValueError:
            raise SourceNotFound() from None  # not a D1 record id: not in this case
        adapter = self._adapter("custody_query")
        reader = getattr(adapter, "record_provenance", None)
        if not callable(reader):
            raise SourceUnavailable("custody_query adapter has no record provenance")
        result = call_source(reader, self.timeout, caller, record_id)
        if result is None:
            raise SourceNotFound()
        if not isinstance(result, Mapping) or result.get("case_id") != caller.case_id:
            logger.error("data port returned a record of another case; call refused")
            raise SourceContractViolation("provider returned data of another case")
        if result.get("record_id") != record_id:
            raise SourceContractViolation("provider returned another record")
        return dict(result)

    # ------------------------------------------------------------------ C-12
    def notify(self, notification: Notification) -> NotificationReceipt:
        """Raw notifier call. Use ``app.cdr.integrations.notifications.deliver_notification``,
        which records failures (mandatory condition 3)."""
        if not isinstance(notification, Notification):
            raise ValueError("a Notification is required")
        adapter = self._adapter("notifier")
        result = call_source(adapter.notify, self.timeout, notification)
        (receipt,), _ = parse_items(NotificationReceipt, [_redump(result)])
        return receipt


__all__ = ["EvidenceReader", "IntegrationGateway", "SourceError"]
