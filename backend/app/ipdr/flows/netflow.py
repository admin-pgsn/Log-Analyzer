"""NetFlow v5, NetFlow v9 (RFC 3954) and IPFIX (RFC 7011) decoders. Standard library only.

Decoders are pure: bytes in, ``FlowRecord`` / ``TemplateDef`` / ``Issue`` items out. Template state
is supplied by the caller through a ``TemplateStore`` so the same code serves live collection and
re-decoding of stored captures (templates persisted in ``flow_template``).

Information elements used (IANA IPFIX registry; NetFlow v9 field types share these numbers):
  1 octets · 2 packets · 85/86 total octets/packets (fallback) · 4 protocol · 7/11 L4 ports ·
  8/12 IPv4 addresses · 27/28 IPv6 addresses · 21/22 flowEnd/StartSysUpTime ·
  150/151 flowStart/EndSeconds · 152/153 flowStart/EndMilliseconds · 160 systemInitTimeMilliseconds ·
  225/226 post-NAT IPv4 src/dst · 227/228 post-NAPT src/dst port · 281/282 post-NAT IPv6 src/dst ·
  34 samplingInterval · 305 samplingPacketInterval. Enterprise-specific elements are skipped.
"""
from __future__ import annotations

import ipaddress
import struct
from dataclasses import dataclass, field
from typing import Protocol

UPTIME_WRAP = 2**32


class DecodeError(ValueError):
    """The datagram is malformed as a whole."""


@dataclass
class FlowRecord:
    src_ip: str
    dst_ip: str
    protocol: int
    src_port: int | None
    dst_port: int | None
    octets: int
    packets: int
    start_ms: int
    end_ms: int
    nat_src_ip: str | None = None
    nat_src_port: int | None = None
    nat_dst_ip: str | None = None
    nat_dst_port: int | None = None
    sampling_rate: int = 1
    time_source: str = "flow"       # flow | export | received
    ref: str = ""                   # position inside the datagram, e.g. "set:2;record:5"


@dataclass(frozen=True)
class TemplateDef:
    protocol: str                   # nfv9 | ipfix
    exporter_ip: str
    domain_id: int
    template_id: int
    fields: tuple[tuple[int, int, int | None], ...]   # (element id, length, enterprise number or None)
    is_options: bool = False
    received_ms: int = 0
    ref: str = ""


@dataclass(frozen=True)
class Issue:
    code: str
    detail: str
    ref: str = ""


Item = FlowRecord | TemplateDef | Issue


class TemplateStore(Protocol):
    def get(self, protocol: str, exporter_ip: str, domain_id: int, template_id: int, at_ms: int) -> TemplateDef | None:
        ...


@dataclass
class MemoryTemplateStore:
    """Latest template per key; ``fallback`` is consulted on a miss (e.g. the database)."""
    fallback: object | None = None
    _t: dict = field(default_factory=dict)

    def put(self, t: TemplateDef) -> bool:
        """Store; return True when the template is new or changed (i.e. worth persisting)."""
        key = (t.protocol, t.exporter_ip, t.domain_id, t.template_id)
        old = self._t.get(key) or self._from_fallback(t.protocol, t.exporter_ip, t.domain_id, t.template_id,
                                                      t.received_ms)
        self._t[key] = t
        return old is None or (old.fields, old.is_options) != (t.fields, t.is_options)

    def get(self, protocol, exporter_ip, domain_id, template_id, at_ms):
        return self._t.get((protocol, exporter_ip, domain_id, template_id)) or \
            self._from_fallback(protocol, exporter_ip, domain_id, template_id, at_ms)

    def _from_fallback(self, *key):
        return self.fallback(*key) if callable(self.fallback) else None


# ------------------------------------------------------------------------------------------ v5
V5_HEADER = struct.Struct("!HHIIIIBBH")
V5_RECORD = struct.Struct("!4s4s4sHHIIIIHHxBBBHHBBxx")


def decode_v5(payload: bytes) -> list[FlowRecord]:
    if len(payload) < V5_HEADER.size:
        raise DecodeError("truncated NetFlow v5 header")
    version, count, uptime, secs, nsecs, _seq, _etype, _eid, sampling = V5_HEADER.unpack_from(payload)
    if version != 5:
        raise DecodeError(f"not NetFlow v5 (version {version})")
    if not 1 <= count <= 30 or len(payload) < V5_HEADER.size + count * V5_RECORD.size:
        raise DecodeError(f"NetFlow v5 record count {count} does not match datagram length {len(payload)}")
    export_ms = secs * 1000 + nsecs // 1_000_000
    rate = sampling & 0x3FFF or 1          # low 14 bits: sampling interval (0 = unsampled)
    out = []
    for i in range(count):
        (src, dst, _nh, _inp, _outp, pkts, octets, first, last, sport, dport, _flags, proto, _tos, _sas, _das,
         _sm, _dm) = V5_RECORD.unpack_from(payload, V5_HEADER.size + i * V5_RECORD.size)
        out.append(FlowRecord(
            str(ipaddress.IPv4Address(src)), str(ipaddress.IPv4Address(dst)), proto, sport, dport, octets, pkts,
            export_ms - (uptime - first) % UPTIME_WRAP, export_ms - (uptime - last) % UPTIME_WRAP,
            sampling_rate=rate, ref=f"record:{i + 1}"))
    return out


# ------------------------------------------------------------------------------ v9 / IPFIX
def _parse_fields(buf: bytes, off: int, n: int, ipfix: bool) -> tuple[tuple, int]:
    fields = []
    for _ in range(n):
        if off + 4 > len(buf):
            raise DecodeError("truncated template field list")
        fid, flen = struct.unpack_from("!HH", buf, off)
        off += 4
        ent = None
        if ipfix and fid & 0x8000:
            if off + 4 > len(buf):
                raise DecodeError("truncated enterprise number")
            ent = struct.unpack_from("!I", buf, off)[0]
            fid &= 0x7FFF
            off += 4
        fields.append((fid, flen, ent))
    return tuple(fields), off


def _templates(proto: str, body: bytes, set_id: int, exporter: str, domain: int, at_ms: int, ref: str) -> list:
    ipfix = proto == "ipfix"
    options = set_id == (3 if ipfix else 1)
    out, off = [], 0
    while len(body) - off >= 4:
        if not options:
            tid, count = struct.unpack_from("!HH", body, off)
            off += 4
            if tid == 0 and count == 0:          # padding
                break
            if count == 0:                        # IPFIX template withdrawal: nothing to decode later
                continue
            fields, off = _parse_fields(body, off, count, ipfix)
        elif ipfix:
            if len(body) - off < 6:
                break
            tid, count, _scope = struct.unpack_from("!HHH", body, off)
            off += 6
            fields, off = _parse_fields(body, off, count, True)
        else:
            if len(body) - off < 6:
                break
            tid, scope_len, opt_len = struct.unpack_from("!HHH", body, off)
            off += 6
            fields, off = _parse_fields(body, off, (scope_len + opt_len) // 4, False)
        if tid < 256:
            raise DecodeError(f"template id {tid} below 256")
        out.append(TemplateDef(proto, exporter, domain, tid, fields, options, at_ms, f"{ref};template:{tid}"))
    return out


def _uint(b: bytes) -> int:
    return int.from_bytes(b, "big")


def _addr(b: bytes) -> str | None:
    if len(b) == 4:
        a = ipaddress.IPv4Address(b)
    elif len(b) == 16:
        a = ipaddress.IPv6Address(b)
    else:
        return None
    return None if a.is_unspecified else str(a)


def _records(t: TemplateDef, body: bytes, ipfix: bool) -> list[dict]:
    fixed = all(flen != 0xFFFF for _, flen, _ in t.fields)
    size = sum(flen for _, flen, _ in t.fields) if fixed else 0
    out, off = [], 0
    while off < len(body):
        if fixed and len(body) - off < size:
            break                                   # set padding
        if not fixed and len(body) - off < 4:
            break
        rec = {}
        for fid, flen, ent in t.fields:
            if flen == 0xFFFF:                      # IPFIX variable length
                if off >= len(body):
                    raise DecodeError("truncated variable-length field")
                flen, off = body[off], off + 1
                if flen == 255:
                    flen, off = struct.unpack_from("!H", body, off)[0], off + 2
            if off + flen > len(body):
                raise DecodeError("truncated data record")
            if ent is None:
                rec[fid] = body[off:off + flen]
            off += flen
        out.append(rec)
    return out


def _to_flow(rec: dict, export_ms: int, uptime: int | None, ref: str) -> FlowRecord | Issue:
    src = _addr(rec.get(8) or rec.get(27) or b"")
    dst = _addr(rec.get(12) or rec.get(28) or b"")
    if src is None or dst is None:
        return Issue("missing_address", "record has no source or destination address", ref)
    g = lambda k: _uint(rec[k]) if k in rec else None
    if 152 in rec and 153 in rec:
        start, end, src_t = g(152), g(153), "flow"
    elif 150 in rec and 151 in rec:
        start, end, src_t = g(150) * 1000, g(151) * 1000, "flow"
    elif 22 in rec and 21 in rec and 160 in rec:
        start, end, src_t = g(160) + g(22), g(160) + g(21), "flow"
    elif 22 in rec and 21 in rec and uptime is not None:
        start = export_ms - (uptime - g(22)) % UPTIME_WRAP
        end = export_ms - (uptime - g(21)) % UPTIME_WRAP
        src_t = "flow"
    else:
        start = end = export_ms
        src_t = "export"
    octets = g(1) if 1 in rec else g(85) or 0
    packets = g(2) if 2 in rec else g(86) or 0
    rate = g(34) or g(305) or 1
    return FlowRecord(src, dst, g(4) or 0, g(7), g(11), octets, packets, start, end,
                      _addr(rec.get(225) or rec.get(281) or b""), g(227) or None,
                      _addr(rec.get(226) or rec.get(282) or b""), g(228) or None, rate, src_t, ref)


def decode_v9(payload: bytes, exporter: str, store, received_ms: int) -> list[Item]:
    if len(payload) < 20:
        raise DecodeError("truncated NetFlow v9 header")
    version, _count, uptime, secs, _seq, source_id = struct.unpack_from("!HHIIII", payload)
    if version != 9:
        raise DecodeError(f"not NetFlow v9 (version {version})")
    return _decode_sets("nfv9", payload, 20, len(payload), exporter, source_id, secs * 1000, uptime, store, received_ms)


def decode_ipfix(payload: bytes, exporter: str, store, received_ms: int) -> list[Item]:
    if len(payload) < 16:
        raise DecodeError("truncated IPFIX header")
    version, length, export_s, _seq, domain = struct.unpack_from("!HHIII", payload)
    if version != 10:
        raise DecodeError(f"not IPFIX (version {version})")
    if not 16 <= length <= len(payload):
        raise DecodeError(f"IPFIX message length {length} exceeds datagram ({len(payload)})")
    return _decode_sets("ipfix", payload, 16, length, exporter, domain, export_s * 1000, None, store, received_ms)


def _decode_sets(proto, payload, off, end, exporter, domain, export_ms, uptime, store, received_ms) -> list[Item]:
    ipfix = proto == "ipfix"
    items: list[Item] = []
    n_set = 0
    while end - off >= 4:
        set_id, set_len = struct.unpack_from("!HH", payload, off)
        if set_len < 4 or off + set_len > end:
            raise DecodeError(f"set {set_id} length {set_len} invalid")
        body = payload[off + 4:off + set_len]
        off += set_len
        n_set += 1
        ref = f"set:{n_set}"
        if set_id in ((2, 3) if ipfix else (0, 1)):
            for t in _templates(proto, body, set_id, exporter, domain, received_ms, ref):
                if store.put(t):             # periodic refreshes of an unchanged template are not re-emitted
                    items.append(t)
        elif set_id >= 256:
            t = store.get(proto, exporter, domain, set_id, received_ms)
            if t is None:
                items.append(Issue("missing_template", f"no template {set_id} known for exporter {exporter} "
                                                       f"domain {domain}", ref))
                continue
            if t.is_options:
                continue                     # options data (exporter metadata), not flows
            for k, rec in enumerate(_records(t, body, ipfix), 1):
                items.append(_to_flow(rec, export_ms, uptime, f"{ref};record:{k}"))
        else:
            items.append(Issue("unknown_set", f"reserved set id {set_id}", ref))
    return items
