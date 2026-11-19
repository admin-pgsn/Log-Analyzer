"""RADIUS accounting (FreeRADIUS detail layout) → aaa_session (format: docs/DATA_FORMATS.md §3).

Records are grouped by ``Acct-Session-Id`` (+ NAS-IP-Address). One aaa_session row per session:

* Start … Stop → closed session.
* Start without Stop at end of file → ``acct_stop = NULL``, ``last_interim`` = latest Interim-Update.
* Interim-Update or Stop without a Start in this file → start derived as
  ``Event-Timestamp − Acct-Session-Time`` (standard RADIUS semantics); marked ``derived_start`` in
  ``source_record_ref``. Without Acct-Session-Time the record is rejected (``orphan_without_session_time``).

Time comes from ``Event-Timestamp`` (UTC epoch); the header line is informational only. Byte
counters are not stored (aaa_session has no volume columns; volumes come from IPDR flows).
"""
from __future__ import annotations

import re
from collections.abc import Iterable, Iterator
from datetime import timedelta

from app.ipdr.ingest import normalize as norm
from app.ipdr.ingest.base import Item, ParseContext, ParseStats, Reject, Row

HEADER_RE = re.compile(r"^[A-Z][a-z]{2} [A-Z][a-z]{2} [ \d]\d \d\d:\d\d:\d\d \d{4}$")
ATTR_RE = re.compile(r"^\s+(?P<k>[A-Za-z0-9-]+) = (?P<v>.*)$")
RAT_TYPES = {"1": "3G", "2": "2G", "6": "4G", "10": "5G"}   # 3GPP TS 29.061 RAT-Type values


def _blocks(lines: Iterable[str]) -> Iterator[tuple[int, list[str]]]:
    block, start = [], 0
    for n, raw in enumerate(lines, start=1):
        line = raw.rstrip("\r\n")
        if line.strip():
            if not block:
                start = n
            block.append(line)
        elif block:
            yield start, block
            block = []
    if block:
        yield start, block


class RadiusDetailParser:
    name = "radius_detail"
    version = "1.0.1"   # 1.0.1 (SEC-18): realm (Called-Station-Id) truncated to its column length (100)
    data_kind = "radius_acct"
    target_table = "aaa_session"

    def parse(self, lines: Iterable[str], ctx: ParseContext, stats: ParseStats) -> Iterator[Item]:
        open_sessions: dict[tuple, dict] = {}
        for line_no, block in _blocks(lines):
            stats.received += 1
            ref = f"line:{line_no}"
            raw = "\n".join(block)
            try:
                attrs = self._attributes(block)
                status = attrs.get("Acct-Status-Type", "")
                sid = attrs.get("Acct-Session-Id", "")
                if not sid:
                    raise norm.NormalizationError("missing_attribute", "Acct-Session-Id")
                if status not in ("Start", "Interim-Update", "Stop"):
                    if status in ("Accounting-On", "Accounting-Off"):
                        stats.parsed += 1     # NAS on/off markers carry no session; nothing to store
                        continue
                    raise norm.NormalizationError("invalid_status_type", f"{status!r}")
                t = norm.ts_epoch(attrs.get("Event-Timestamp") or attrs.get("Timestamp", ""))
                key = (sid, attrs.get("NAS-IP-Address", ""))
                session = open_sessions.get(key)

                if status == "Start":
                    if session is not None:
                        raise norm.NormalizationError("duplicate_start", f"session {sid} already started")
                    open_sessions[key] = self._session(attrs, ctx, t, ref)
                    stats.parsed += 1
                    continue

                if session is None:
                    st = attrs.get("Acct-Session-Time", "")
                    if not st.isdigit():
                        raise norm.NormalizationError("orphan_without_session_time",
                                                      f"{status} for unknown session {sid} without Acct-Session-Time")
                    session = self._session(attrs, ctx, t - timedelta(seconds=int(st)), f"{ref}(derived_start)")
                    open_sessions[key] = session
                if t < session["acct_start"]:
                    raise norm.NormalizationError("event_before_start", f"{status} earlier than session start")
                if status == "Interim-Update":
                    session["last_interim"] = max(t, session["last_interim"] or t)
                    stats.parsed += 1
                    continue
                session["acct_stop"] = t
                session["source_record_ref"] += f",{ref}"
                del open_sessions[key]
                stats.parsed += 1
                yield Row(self.target_table, session)
            except norm.NormalizationError as exc:
                stats.rejected += 1
                yield Reject.make(ref, exc.code, exc.detail, raw)

        for session in sorted(open_sessions.values(), key=lambda s: (s["acct_start"], s["session_id"])):
            yield Row(self.target_table, session)

    @staticmethod
    def _attributes(block: list[str]) -> dict[str, str]:
        if not HEADER_RE.match(block[0]):
            raise norm.NormalizationError("unparseable_record", f"bad header line {block[0]!r}")
        attrs: dict[str, str] = {}
        for line in block[1:]:
            m = ATTR_RE.match(line)
            if not m:
                raise norm.NormalizationError("unparseable_record", f"bad attribute line {line!r}")
            v = m["v"].strip()
            if len(v) >= 2 and v[0] == v[-1] == '"':
                v = v[1:-1]
            attrs[m["k"]] = v
        return attrs

    @staticmethod
    def _session(attrs: dict[str, str], ctx: ParseContext, start, ref: str) -> dict:
        framed = attrs.get("Framed-IP-Address")
        if not framed:
            raise norm.NormalizationError("missing_attribute", "Framed-IP-Address")
        msisdn = norm.msisdn_e164(attrs["Calling-Station-Id"], ctx.country_code) if attrs.get("Calling-Station-Id") else None
        imsi = norm.imsi(attrs["3GPP-IMSI"]) if attrs.get("3GPP-IMSI") else None
        if msisdn is None and imsi is None:
            raise norm.NormalizationError("missing_identity", "neither Calling-Station-Id nor 3GPP-IMSI present")
        imei = imeisv = None
        if attrs.get("3GPP-IMEISV"):
            imei, imeisv = norm.imei_from_imeisv(attrs["3GPP-IMEISV"])
        nas = norm.ip(attrs["NAS-IP-Address"], "NAS-IP-Address") if attrs.get("NAS-IP-Address") else None
        rat = attrs.get("3GPP-RAT-Type")
        return {
            "operator_id": ctx.operator_id, "realm": (attrs.get("Called-Station-Id") or "")[:100] or None,
            "framed_ip": norm.ip(framed, "Framed-IP-Address"), "msisdn": msisdn, "imsi": imsi, "imei": imei,
            "imeisv": imeisv, "session_id": attrs["Acct-Session-Id"][:128], "nas_ip": nas, "acct_start": start,
            "acct_stop": None, "last_interim": None, "rat_type": RAT_TYPES.get(rat, rat[:16] if rat else None),
            "cell_id": None, "source_record_ref": ref,
        }
