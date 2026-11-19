"""Masking by default with audited, case-scoped unmasking (ARCHITECTURE §7.2, IPDR-12).

* MSISDN  ``919876543210``    → ``9198XXXXX210``   (country code + 2 digits, last 3; shown as
  ``+91 98XXX XX210`` by the UI and in exports, ``app.ingest.identity.display_msisdn``)
* IMSI    ``404991234567890`` → ``40499XXXXXXXX90``  (MCC+MNC, last 2)
* IMEI    ``001245001234567`` → ``00124500XXXXXX7``  (TAC, check digit)
* IPv4    ``100.64.12.34``    → ``100.64.x.x``;  IPv6 → first three hextets + ``:x:x:x:x:x``
* subscriber details (2026-11-11): name → initials, address → city and state only, e-mail → first letter,
  ID document → type only (numbers replaced by X), alternate number like an MSISDN

A principal sees unmasked values only with the ``unmask.request`` permission **and** an active grant
for an open case: not revoked, not expired, and approved when ``UNMASK_REQUIRES_APPROVAL`` is set.
Since 2026-11-11 (owner, E10) masking is **off by default** (``MASKING_ENABLED=false``): ``policy_for`` then
unmasks every response (reason ``masking switched off``); the views stay audited with ``unmasked: true``.
Every response that reveals identities must be audited by the endpoint that produces it
(``data.unmasked_view``), with the grant id and case.
"""
from __future__ import annotations

import ipaddress
import re
import uuid
from dataclasses import dataclass

from sqlalchemy import text
from sqlalchemy.engine import Connection

from app.ipdr.security.permissions import UNMASK_REQUEST

IDENTITY_FIELDS = {"msisdn": "msisdn", "a_msisdn": "msisdn", "b_number": "msisdn", "imsi": "imsi", "imei": "imei",
                   "imeisv": "imei",
                   "subscriber_ip": "ip", "framed_ip": "ip", "private_ip": "ip",
                   # 2026-11-11: subscriber details from the case workbook (customer records)
                   "alt_msisdn": "msisdn", "subscriber_name": "name", "subscriber_address": "address",
                   "subscriber_email": "email", "id_document": "document"}


def mask_msisdn(v: str | None) -> str | None:
    if not v:
        return v
    return v[:4] + "X" * (len(v) - 7) + v[-3:] if len(v) > 7 else "X" * len(v)


def mask_imsi(v: str | None) -> str | None:
    return v[:5] + "X" * (len(v) - 7) + v[-2:] if v and len(v) > 7 else v and "X" * len(v)


def mask_imei(v: str | None) -> str | None:
    return v[:8] + "X" * (len(v) - 9) + v[-1:] if v and len(v) > 9 else v and "X" * len(v)


def mask_ip(v: str | None) -> str | None:
    if not v:
        return v
    a = ipaddress.ip_address(str(v))
    if a.version == 4:
        o = str(a).split(".")
        return f"{o[0]}.{o[1]}.x.x"
    return ":".join(a.exploded.split(":")[:3]) + ":x:x:x:x:x"


def mask_name(v: str | None) -> str | None:
    """``Rohit Malhotra`` → ``R**** M*******`` (initials only)."""
    return v and " ".join(w[:1] + "*" * (len(w) - 1) for w in v.split())


def mask_address(v: str | None) -> str | None:
    """Only the last two comma-separated parts (city, state + PIN) stay: ``XXXX, Hyderabad, Telangana 500034``."""
    if not v:
        return v
    parts = [p.strip() for p in v.split(",")]
    return ", ".join(["XXXX", *parts[-2:]]) if len(parts) > 2 else "XXXX"


def mask_email(v: str | None) -> str | None:
    if not v:
        return v
    user, _, domain = v.partition("@")
    return f"{user[:1]}***@{domain}" if domain else "***"


def mask_document(v: str | None) -> str | None:
    """Every digit and every letter-digit group becomes X; the document type stays readable."""
    return v and re.sub(r"[0-9]", "X", re.sub(r"\b(?=[A-Z0-9/]*[0-9])[A-Z0-9/]{4,}\b", lambda m: "X" * len(m.group()), v))


MASKERS = {"msisdn": mask_msisdn, "imsi": mask_imsi, "imei": mask_imei, "ip": mask_ip, "name": mask_name,
           "address": mask_address, "email": mask_email, "document": mask_document}


@dataclass(frozen=True)
class MaskingPolicy:
    unmasked: bool
    case_ref: str | None = None
    grant_id: uuid.UUID | None = None
    reason: str = "masked by default"

    def apply(self, record: dict) -> dict:
        """Copy of ``record`` with identity fields masked unless this policy unmasks."""
        if self.unmasked:
            return dict(record)
        return {k: (MASKERS[IDENTITY_FIELDS[k]](v) if k in IDENTITY_FIELDS and v is not None else v)
                for k, v in record.items()}


MASKED = MaskingPolicy(False)


def policy_for(conn: Connection, principal, case_ref: str | None, *, approval_required: bool,
               masking: bool = True) -> MaskingPolicy:
    """Decide masking for ``principal`` (needs ``.user_id`` and ``.permissions``) within ``case_ref``.
    ``masking=False`` (setting ``MASKING_ENABLED``, E10): identities are shown without a grant."""
    if not masking:
        return MaskingPolicy(True, case_ref, None, "masking switched off")
    if UNMASK_REQUEST not in principal.permissions:
        return MaskingPolicy(False, case_ref, None, "role cannot unmask")
    if not case_ref:
        return MaskingPolicy(False, None, None, "no case reference given")
    row = conn.execute(
        text("SELECT g.id FROM unmask_grants g JOIN case_links c ON c.id = g.case_id "
             "WHERE g.user_id = :u AND c.case_ref = :case AND c.status = 'open' AND g.revoked_at IS NULL "
             "AND g.expires_at > now() AND (NOT :approval OR g.approved_by IS NOT NULL) "
             "ORDER BY g.expires_at DESC LIMIT 1"),
        {"u": principal.user_id, "case": case_ref, "approval": approval_required},
    ).first()
    if row is None:
        return MaskingPolicy(False, case_ref, None, "no active unmask grant for this case")
    return MaskingPolicy(True, case_ref, row.id, "active unmask grant")
