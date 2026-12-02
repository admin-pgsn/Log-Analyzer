"""DEV-ONLY log-only ``Notifier`` (C-12, PROPOSED). Port ``notifier``, key ``dev_log``.

Writes one sanitised log line per notification (no identifiers: ``Notification`` refuses
them) and de-duplicates by ``dedup_key`` in memory. Receipt ids are labelled
``SAMPLE-D3-v1-NTF-...``. Refused in production.
"""

from __future__ import annotations

import hashlib
import logging
import threading

from app.cdr.core.location_config import Settings
from app.cdr.integrations.models import Notification, NotificationReceipt

logger = logging.getLogger("d3.dev_notifier")


class SampleLogNotifier:
    def __init__(self) -> None:
        self._seen: set[str] = set()
        self._lock = threading.Lock()

    def notify(self, notification: Notification, *, timeout_seconds: float) -> NotificationReceipt:
        if not isinstance(notification, Notification):
            raise ValueError("a Notification is required")
        receipt_id = (
            "SAMPLE-D3-v1-NTF-" + hashlib.sha256(notification.dedup_key.encode()).hexdigest()[:16]
        )
        with self._lock:
            duplicate = notification.dedup_key in self._seen
            self._seen.add(notification.dedup_key)
        if not duplicate:
            logger.info(
                "SAMPLE notification kind=%s severity=%s reference=%s:%s case=%s",
                notification.kind,
                notification.severity.value,
                notification.reference_type,
                notification.reference_id,
                notification.case_id or "-",
            )
        return NotificationReceipt(receipt_id=receipt_id, duplicate=duplicate)


def build_sample_notifier(settings: Settings) -> SampleLogNotifier:
    """Factory used by ``app.cdr.integrations.loader``. Refused in production."""
    if settings.is_production:
        raise RuntimeError("DEV-ONLY log notifier refused in production")
    return SampleLogNotifier()
