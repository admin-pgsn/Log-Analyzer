"""3GPP PGW-CDR (TS 32.298 ``PGWRecord``, ASN.1 BER) → aaa_session (SEC-20; format: docs/DATA_FORMATS.md §7).

A file is a sequence of BER-encoded ``CallEventRecord`` values; each must be the ``pGWRecord [79]`` alternative with
``recordType`` 85. The fields used (context tags of ``PGWRecord``):

====  ======================  =============================================================
 [3]  servedIMSI              TBCD → ``imsi``
 [4]  p-GWAddress             GSNAddress → ``nas_ip`` (the gateway that owns the charging id)
 [5]  chargingID              INTEGER → ``session_id`` (with the P-GW address: the session key)
 [7]  accessPointNameNI       IA5String → ``realm``
 [9]  servedPDPPDNAddress     PDPAddress → ``framed_ip``
[13]  recordOpeningTime       TimeStamp (BCD YYMMDDhhmmss, sign, hhmm offset) → start of this record
[14]  duration                INTEGER seconds
[15]  causeForRecClosing      INTEGER; partial-record causes (16–19, 21–24) keep the session open
[17]  recordSequenceNumber    INTEGER (partial records of one session)
[22]  servedMSISDN            AddressString (TON/NPI octet + TBCD) → ``msisdn``
[29]  servedIMEISV            TBCD → ``imeisv`` and ``imei``
[30]  rATType                 INTEGER (1 UTRAN 3G, 2 GERAN 2G, 6 EUTRAN 4G, 10 NR 5G) → ``rat_type``
====  ======================  =============================================================

Partial records of one session (same P-GW address and charging id) are merged within the file: the session starts
at the earliest opening time; if the last record (highest sequence number) closed for a final cause, the session
stops at the latest record end, otherwise it stays open (``acct_stop`` NULL) with ``last_interim`` = the latest end
of a partial record. Like RADIUS (L-13), records of one session in different files are not merged.

Counting: every top-level record is received and ends up parsed or rejected. If a record's framing is broken
(length past the end of the file), the rest of the file cannot be delimited and is rejected as one record.
"""
from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import BinaryIO

from app.ipdr.ingest import normalize as norm
from app.ipdr.ingest.asn1 import CONTEXT, MAX_RECORD_BYTES, Asn1Error, Tlv, decode_one, header, integer, tbcd
from app.ipdr.ingest.base import Item, ParseContext, ParseStats, Reject, Row

PGW_RECORD_TAG = 79
PGW_RECORD_TYPE = 85
PARTIAL_CAUSES = frozenset({16, 17, 18, 19, 21, 22, 23, 24})   # volume/time limit, node/RAT/time-zone/PLMN change
RAT_TYPES = {1: "3G", 2: "2G", 6: "4G", 10: "5G"}
EXCERPT_BYTES = 900                                            # hex excerpt ≤ 2000 characters


@dataclass
class _Record:
    ref: str
    pgw: str
    charging_id: int
    framed_ip: str
    opening: datetime
    duration: int
    cause: int
    seq: int | None
    imsi: str | None
    msisdn: str | None
    imei: str | None
    imeisv: str | None
    apn: str | None
    rat: str | None

    @property
    def end(self) -> datetime:
        return self.opening + timedelta(seconds=self.duration)


@dataclass
class _Session:
    records: list[_Record] = field(default_factory=list)
    seqs: set[int] = field(default_factory=set)


def _need(rec: Tlv, number: int, name: str) -> Tlv:
    c = rec.child(number)
    if c is None:
        raise Asn1Error("missing_field", name)
    return c


def address(node: Tlv) -> str:
    """An IP address inside GSNAddress / PDPAddress: the innermost 4- or 16-octet primitive (the CHOICE nesting
    differs between the two types and between releases)."""
    stack = [node]
    while stack:
        n = stack.pop(0)
        if not n.constructed and len(n.value) in (4, 16):
            return norm.ip(".".join(str(b) for b in n.value) if len(n.value) == 4
                           else ":".join(n.value[i:i + 2].hex() for i in range(0, 16, 2)), f"[{node.number}]")
        stack.extend(n.children)
    raise Asn1Error("bad_address", f"no IPv4/IPv6 octets in [{node.number}]")


def _bcd2(b: int) -> int:
    hi, lo = b >> 4, b & 0x0F
    if hi > 9 or lo > 9:
        raise Asn1Error("bad_timestamp", f"non-BCD octet 0x{b:02X}")
    return hi * 10 + lo


def timestamp(raw: bytes) -> datetime:
    """TS 32.298 TimeStamp: YYMMDDhhmmss in BCD, an ASCII sign, hhmm offset in BCD → aware UTC datetime."""
    if len(raw) != 9 or raw[6] not in (0x2B, 0x2D):
        raise Asn1Error("bad_timestamp", f"expected 9 octets with a +/- sign octet, got {raw.hex()}")
    yy, mo, dd, hh, mi, ss = (_bcd2(b) for b in raw[:6])
    oh, om = _bcd2(raw[7]), _bcd2(raw[8])
    try:
        offset = timedelta(hours=oh, minutes=om) * (1 if raw[6] == 0x2B else -1)
        local = datetime(2000 + yy, mo, dd, hh, mi, ss, tzinfo=timezone(offset))
    except ValueError as exc:
        raise Asn1Error("bad_timestamp", f"{raw.hex()}: {exc}") from None
    return local.astimezone(timezone.utc)


def msisdn(raw: bytes, country_code: str) -> str:
    """AddressString: octet 1 = extension/type of number/numbering plan, then TBCD digits."""
    if len(raw) < 2:
        raise Asn1Error("bad_msisdn", "AddressString too short")
    digits = tbcd(raw[1:])
    international = (raw[0] >> 4) & 0x07 == 0x01
    return norm.msisdn_e164(("+" if international else "") + digits, country_code)


class PgwCdrParser:
    name = "pgw_cdr"
    version = "1.0.0"
    data_kind = "pgw_cdr"
    target_table = "aaa_session"
    binary = True

    def _record(self, tlv: Tlv, ctx: ParseContext, ref: str) -> _Record:
        if not (tlv.cls == CONTEXT and tlv.constructed and tlv.number == PGW_RECORD_TAG):
            raise Asn1Error("unsupported_record_type",
                            f"top-level tag class {tlv.cls} [{tlv.number}]; only pGWRecord [79] is supported")
        rt = tlv.child(0)
        if rt is not None and integer(rt.primitive()) != PGW_RECORD_TYPE:
            raise Asn1Error("unsupported_record_type", f"recordType {integer(rt.primitive())}, expected 85 (pGWRecord)")
        charging_id = integer(_need(tlv, 5, "chargingID").primitive())
        if charging_id < 0:
            raise Asn1Error("bad_integer", "negative chargingID")
        pgw = address(_need(tlv, 4, "p-GWAddress"))
        framed = address(_need(tlv, 9, "servedPDPPDNAddress"))
        opening = timestamp(_need(tlv, 13, "recordOpeningTime").primitive())
        duration = integer(_need(tlv, 14, "duration").primitive())
        if not 0 <= duration <= norm.INT_MAX:
            raise Asn1Error("bad_duration", f"duration {duration}")
        cause_t, seq_t = tlv.child(15), tlv.child(17)
        cause = integer(cause_t.primitive()) if cause_t is not None else 0
        seq = integer(seq_t.primitive()) if seq_t is not None else None
        imsi_t, msisdn_t, imeisv_t = tlv.child(3), tlv.child(22), tlv.child(29)
        imsi = norm.imsi(tbcd(imsi_t.primitive())) if imsi_t is not None else None
        msn = msisdn(msisdn_t.primitive(), ctx.country_code) if msisdn_t is not None else None
        if imsi is None and msn is None:
            raise norm.NormalizationError("missing_identity", "neither servedIMSI nor servedMSISDN present")
        imei = imeisv = None
        if imeisv_t is not None:
            imei, imeisv = norm.imei_from_imeisv(tbcd(imeisv_t.primitive()))
        apn_t, rat_t = tlv.child(7), tlv.child(30)
        apn = None
        if apn_t is not None:
            try:
                apn = apn_t.primitive().decode("ascii").strip()[:100] or None
            except UnicodeDecodeError:
                raise Asn1Error("bad_string", "accessPointNameNI is not IA5 (ASCII) text") from None
        rat = None
        if rat_t is not None:
            v = integer(rat_t.primitive())
            rat = RAT_TYPES.get(v, str(v)[:16])
        return _Record(ref, pgw, charging_id, framed, opening, duration, cause, seq, imsi, msn, imei, imeisv, apn, rat)

    def parse(self, stream: BinaryIO, ctx: ParseContext, stats: ParseStats) -> Iterator[Item]:
        data = stream.read()
        sessions: dict[tuple[str, int], _Session] = {}
        pos, n = 0, 0
        while pos < len(data):
            n += 1
            stats.received += 1
            ref = f"rec:{n}@{pos}"
            excerpt = data[pos:pos + EXCERPT_BYTES].hex()
            try:
                _, _, _, length, start = header(data, pos, len(data))
                if length is not None and length > MAX_RECORD_BYTES:
                    raise Asn1Error("record_too_large", f"{length} octets (limit {MAX_RECORD_BYTES})")
                tlv = decode_one(data, pos)
            except Asn1Error as exc:
                stats.rejected += 1
                yield Reject.make(ref, exc.code, f"{exc.detail}; the rest of the file ({len(data) - pos} octets) "
                                                 "cannot be delimited", excerpt)
                break
            pos = tlv.end
            try:
                rec = self._record(tlv, ctx, ref)
                s = sessions.setdefault((rec.pgw, rec.charging_id), _Session())
                if rec.seq is not None and rec.seq in s.seqs:
                    raise Asn1Error("duplicate_record", f"recordSequenceNumber {rec.seq} of charging id "
                                                        f"{rec.charging_id} at {rec.pgw} already seen")
            except (Asn1Error, norm.NormalizationError) as exc:
                stats.rejected += 1
                yield Reject.make(ref, exc.code, exc.detail, excerpt)
                continue
            if rec.seq is not None:
                s.seqs.add(rec.seq)
            s.records.append(rec)
            stats.parsed += 1
        rows = [self._merge(key, s, ctx) for key, s in sessions.items()]
        for row in sorted(rows, key=lambda r: (r["acct_start"], r["session_id"], str(r["nas_ip"]))):
            yield Row(self.target_table, row)

    @staticmethod
    def _merge(key: tuple[str, int], s: _Session, ctx: ParseContext) -> dict:
        recs = sorted(s.records, key=lambda r: (r.seq if r.seq is not None else -1, r.opening))
        first = min(recs, key=lambda r: r.opening)
        last = recs[-1]
        partial_ends = [r.end for r in recs if r.cause in PARTIAL_CAUSES]
        closed = last.cause not in PARTIAL_CAUSES
        refs = ",".join(r.ref for r in recs)
        return {
            "operator_id": ctx.operator_id, "realm": first.apn, "framed_ip": first.framed_ip,
            "msisdn": first.msisdn, "imsi": first.imsi, "imei": first.imei, "imeisv": first.imeisv,
            "session_id": str(key[1]), "nas_ip": key[0], "acct_start": first.opening,
            "acct_stop": max(r.end for r in recs) if closed else None,
            "last_interim": max(partial_ends) if partial_ends else None,
            "rat_type": first.rat, "cell_id": None,
            "source_record_ref": refs if len(refs) <= 200 else refs[:196] + ",...",
        }
