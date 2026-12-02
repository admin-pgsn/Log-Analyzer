"""DEV-ONLY ``EvidenceSource`` (C-04, PROPOSED) over the SYNTHETIC SAMPLE-D3-v1 fixtures.

Port ``evidence_source``, adapter key ``dev_sample``. Metadata comes from
``evidence.jsonl``; the bytes from ``evidence/<evidence_id>.bin`` (files verified against the
SHA-256 manifest). ``SAMPLE-D3-v1-EV-1-03-TAMPERED`` is a tampered copy: its recorded hash is
that of the original ``EV-1-01`` while one byte of its content differs (for D3-13 tests).

Evidence of another case is reported as not found (existence is not revealed). The stream
is read-only and must be closed. Refused in production.
"""

from __future__ import annotations

from pathlib import Path
from typing import BinaryIO

from app.cdr.core.location_config import Settings
from app.cdr.integrations.models import EvidenceMeta, parse_items
from app.cdr.integrations.sources import CallerContext, CallerContextError, SourceNotFound
from app.cdr.integrations.sample_adapters.sample_data import FIXTURE_ROOT, fixture_path, read_jsonl


class SampleEvidenceStream:
    """Read-only chunk stream over one SAMPLE evidence file."""

    def __init__(self, path: Path, chunk_size: int) -> None:
        if chunk_size < 1:
            raise ValueError("chunk_size must be positive")
        self.size_bytes = path.stat().st_size
        self._chunk_size = chunk_size
        self._handle: BinaryIO | None = path.open("rb")

    def next_chunk(self) -> bytes | None:
        if self._handle is None:
            raise ValueError("stream is closed")
        chunk = self._handle.read(self._chunk_size)
        return chunk or None

    def close(self) -> None:
        if self._handle is not None:
            self._handle.close()
            self._handle = None


def _require_caller(caller: object) -> CallerContext:
    if not isinstance(caller, CallerContext):
        raise CallerContextError("a CallerContext is required")
    return caller


class SampleEvidenceSource:
    def __init__(self, metas: tuple[EvidenceMeta, ...], root: Path = FIXTURE_ROOT) -> None:
        self._metas = {m.evidence_id: m for m in metas}
        self._root = root

    def _meta(self, caller: CallerContext, evidence_id: str) -> EvidenceMeta:
        meta = self._metas.get(evidence_id)
        if meta is None or meta.case_id != caller.case_id:
            raise SourceNotFound()  # unknown or another case: existence is not revealed
        return meta

    def get(
        self, caller: CallerContext, evidence_id: str, *, timeout_seconds: float
    ) -> EvidenceMeta:
        return self._meta(_require_caller(caller), evidence_id)

    def open_stream(
        self,
        caller: CallerContext,
        evidence_id: str,
        *,
        chunk_size: int,
        timeout_seconds: float,
    ) -> SampleEvidenceStream:
        meta = self._meta(_require_caller(caller), evidence_id)
        path = fixture_path(f"evidence/{meta.evidence_id}.bin", self._root)
        return SampleEvidenceStream(path, chunk_size)


def load_sample_evidence(root: Path = FIXTURE_ROOT) -> tuple[EvidenceMeta, ...]:
    metas, _ = parse_items(EvidenceMeta, read_jsonl("evidence.jsonl", root))
    return metas


def build_sample_evidence_source(settings: Settings) -> SampleEvidenceSource:
    """Factory used by ``app.cdr.integrations.loader``. Refused in production."""
    if settings.is_production:
        raise RuntimeError("DEV-ONLY SAMPLE evidence source refused in production")
    return SampleEvidenceSource(load_sample_evidence())
