"""Parser plugin contract (ARCHITECTURE §14.4 swap point ``ParserPlugin``).

A plugin turns the text lines of one source file into normalised rows for one target table, plus
rejects with reason codes. It never touches the database; the importer owns transactions and the
``RecordSink`` owns writing. Stage 2 replaces plugins (e.g. with Vector/VRL), not their callers.

Counting rule: a *source record* is one CSV data row, one log line, or one RADIUS detail block.
``stats.received`` counts every source record; each one ends up in exactly one of ``stats.parsed``
or ``stats.rejected``, so ``received == parsed + rejected`` (enforced by the DB for completed
batches). A parsed record may contribute to a row emitted later (e.g. a CGNAT RELEASE completes
the row started by its ALLOC).
"""
from __future__ import annotations

from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, field
from typing import Protocol, runtime_checkable
from zoneinfo import ZoneInfo

MAX_EXCERPT = 2000   # ingest_rejects.raw_excerpt CHECK


class ParseError(RuntimeError):
    """The file as a whole cannot be parsed (e.g. missing CSV columns); the batch fails."""


@dataclass(frozen=True)
class ParseContext:
    operator_id: int
    timezone: ZoneInfo
    country_code: str = "91"          # India (app.ingest.identity.COUNTRY_CODE)
    # Flow parsers (SEC-05): the operator's subscriber address space, and a lookup for templates
    # persisted by earlier batches: (protocol, exporter_ip, domain_id, template_id, at_ms) → TemplateDef | None.
    subscriber_networks: tuple = ()
    template_lookup: Callable | None = None


@dataclass
class ParseStats:
    received: int = 0
    parsed: int = 0
    rejected: int = 0
    rows: dict[str, int] = field(default_factory=dict)


@dataclass(frozen=True)
class Row:
    table: str
    values: dict


@dataclass(frozen=True)
class Reject:
    source_record_ref: str
    reason_code: str
    reason_detail: str
    raw_excerpt: str | None

    @staticmethod
    def make(ref: str, code: str, detail: str, raw: str | None) -> "Reject":
        excerpt = None if raw is None else raw[:MAX_EXCERPT]
        return Reject(ref, code, detail[:1000], excerpt)


Item = Row | Reject


@runtime_checkable
class ParserPlugin(Protocol):
    """``parse`` receives text lines, or a binary stream when the plugin sets ``binary = True``."""
    name: str
    version: str
    data_kind: str      # ingest_batches.data_kind
    target_table: str

    def parse(self, lines: Iterable[str], ctx: ParseContext, stats: ParseStats) -> Iterator[Item]:
        ...
