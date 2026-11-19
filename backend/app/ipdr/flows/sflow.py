"""sFlow version 5 decoder (sflow.org sFlow v5 specification). Standard library only.

Each flow sample (standard format 1 or expanded format 3) that carries a raw packet header record
(format 1) becomes one ``FlowRecord`` describing **one sampled packet**:

* ``octets`` = frame length minus stripped bytes, ``packets`` = 1;
* ``sampling_rate`` = the sample's 1-in-N rate, stored as is: scaling to estimated totals is done
  explicitly at query time, never hidden (ARCHITECTURE §5.1);
* sFlow carries no flow start/end, so both are the datagram receive time (``time_source='received'``).

Counter samples (formats 2 and 4) carry no flows and are skipped without counting.
"""
from __future__ import annotations

import struct

from app.ipdr.flows.netflow import DecodeError, FlowRecord, Issue
from app.ipdr.flows.packet import ETH_IPV4, ETH_IPV6, PacketError, parse_ip, strip_ethernet

HEADER_ETHERNET, HEADER_IPV4, HEADER_IPV6 = 1, 11, 12


def _u32(buf: bytes, off: int) -> int:
    if off + 4 > len(buf):
        raise DecodeError("truncated sFlow datagram")
    return struct.unpack_from("!I", buf, off)[0]


def decode_sflow(payload: bytes, received_ms: int) -> list[FlowRecord | Issue]:
    if _u32(payload, 0) != 5:
        raise DecodeError(f"not sFlow v5 (version {_u32(payload, 0)})")
    addr_type = _u32(payload, 4)
    off = 8 + {1: 4, 2: 16}.get(addr_type, -1)
    if off < 8:
        raise DecodeError(f"unknown agent address type {addr_type}")
    off += 12                                   # sub-agent id, sequence, uptime
    n_samples = _u32(payload, off)
    off += 4
    items: list[FlowRecord | Issue] = []
    for k in range(1, n_samples + 1):
        fmt, length = _u32(payload, off), _u32(payload, off + 4)
        body = payload[off + 8:off + 8 + length]
        if len(body) < length:
            raise DecodeError("truncated sFlow sample")
        off += 8 + length
        enterprise, sformat = fmt >> 12, fmt & 0xFFF
        if enterprise != 0 or sformat not in (1, 3):
            continue                            # counter samples / vendor samples: not flows
        items.append(_flow_sample(body, sformat == 3, received_ms, f"sample:{k}"))
    return items


def _flow_sample(body: bytes, expanded: bool, received_ms: int, ref: str) -> FlowRecord | Issue:
    rate = _u32(body, 12 if expanded else 8)
    off = 44 if expanded else 32                # offset of number of flow records
    n_records = _u32(body, off - 4)
    for _ in range(n_records):
        rfmt, rlen = _u32(body, off), _u32(body, off + 4)
        rec = body[off + 8:off + 8 + rlen]
        off += 8 + rlen
        if rfmt != 1:                           # only the raw packet header record carries a 5-tuple
            continue
        if len(rec) < 16:
            return Issue("bad_packet_header", "raw packet header record shorter than 16 bytes", ref)
        proto_hdr, frame_len, stripped, hdr_len = struct.unpack_from("!IIII", rec)
        header = rec[16:16 + hdr_len]
        try:
            if proto_hdr == HEADER_ETHERNET:
                ethertype, l3 = strip_ethernet(header)
                if ethertype not in (ETH_IPV4, ETH_IPV6):
                    return Issue("non_ip_sample", f"ethertype 0x{ethertype:04x}", ref)
            elif proto_hdr in (HEADER_IPV4, HEADER_IPV6):
                l3 = header
            else:
                return Issue("unsupported_header", f"header protocol {proto_hdr}", ref)
            ip = parse_ip(l3)
        except PacketError as exc:
            return Issue("bad_packet_header", str(exc), ref)
        return FlowRecord(ip.src_ip, ip.dst_ip, ip.protocol, ip.src_port, ip.dst_port,
                          max(0, frame_len - stripped), 1, received_ms, received_ms,
                          sampling_rate=max(1, rate), time_source="received", ref=ref)
    return Issue("no_packet_header", "flow sample without a raw packet header record", ref)

