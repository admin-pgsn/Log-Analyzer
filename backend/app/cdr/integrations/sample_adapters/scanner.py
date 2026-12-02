"""DEV-ONLY malware scanner (adapter key ``dev_marker`` for port ``malware_scanner``).

Simulates scanner outcomes using harmless SAMPLE marker strings - no real malware and no
EICAR test string are used (so local antivirus tools are not triggered):

    SAMPLE-D3-v1-MALWARE-TEST-MARKER   -> DETECTED ("SAMPLE.TestMarker")
    SAMPLE-D3-v1-SCAN-INCONCLUSIVE     -> INCONCLUSIVE
    SAMPLE-D3-v1-SCAN-ERROR            -> ERROR
    SAMPLE-D3-v1-SCAN-UNAVAILABLE      -> raises ConnectionError (scanner unreachable)
    SAMPLE-D3-v1-SCAN-TIMEOUT          -> sleeps past the timeout
    (none of the above)                -> CLEAN

It reads only the provided chunks and never executes anything.
"""

from __future__ import annotations

import time
from collections.abc import Iterable

from app.cdr.core.location_config import Settings
from app.cdr.integrations.ports import ScanResult, ScanVerdict

ENGINE = "SAMPLE-D3-v1-dev-marker-scanner"
MALWARE_MARKER = b"SAMPLE-D3-v1-MALWARE-TEST-MARKER"
INCONCLUSIVE_MARKER = b"SAMPLE-D3-v1-SCAN-INCONCLUSIVE"
ERROR_MARKER = b"SAMPLE-D3-v1-SCAN-ERROR"
UNAVAILABLE_MARKER = b"SAMPLE-D3-v1-SCAN-UNAVAILABLE"
TIMEOUT_MARKER = b"SAMPLE-D3-v1-SCAN-TIMEOUT"
_MARKERS = (MALWARE_MARKER, INCONCLUSIVE_MARKER, ERROR_MARKER, UNAVAILABLE_MARKER, TIMEOUT_MARKER)
_OVERLAP = max(len(m) for m in _MARKERS)


class MarkerScanner:
    def __init__(self, *, available: bool = True) -> None:
        self.available = available

    def scan(
        self,
        chunks: Iterable[bytes],
        *,
        size_bytes: int,
        scan_reference: str,
        timeout_seconds: float,
    ) -> ScanResult:
        if not self.available:
            raise ConnectionError("DEV scanner configured as unavailable")
        found: set[bytes] = set()
        tail = b""
        scanned = 0
        for chunk in chunks:  # exceptions from chunks (integrity failures) propagate
            scanned += len(chunk)
            window = tail + chunk
            found.update(m for m in _MARKERS if m in window)
            tail = window[-_OVERLAP:]
        if UNAVAILABLE_MARKER in found:
            raise ConnectionError("simulated scanner connection failure")
        if TIMEOUT_MARKER in found:
            time.sleep(timeout_seconds + 0.5)
        if MALWARE_MARKER in found:
            return ScanResult(
                ScanVerdict.DETECTED,
                ENGINE,
                "1",
                "SAMPLE-sigs-1",
                ("SAMPLE.TestMarker",),
                "test marker found",
                scanned,
            )
        if INCONCLUSIVE_MARKER in found:
            return ScanResult(
                ScanVerdict.INCONCLUSIVE,
                ENGINE,
                "1",
                "SAMPLE-sigs-1",
                detail="simulated inconclusive result",
                scanned_bytes=scanned,
            )
        if ERROR_MARKER in found:
            return ScanResult(
                ScanVerdict.ERROR,
                ENGINE,
                "1",
                "SAMPLE-sigs-1",
                detail="simulated engine error",
                scanned_bytes=scanned,
            )
        return ScanResult(ScanVerdict.CLEAN, ENGINE, "1", "SAMPLE-sigs-1", scanned_bytes=scanned)


def build_marker_scanner(settings: Settings) -> MarkerScanner:
    if settings.is_production:
        raise RuntimeError("DEV-ONLY scanner refused in production")
    return MarkerScanner()
