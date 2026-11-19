"""Minimal L2/L3/L4 header parsing (Ethernet, 802.1Q, IPv4, IPv6, TCP, UDP). Standard library only.

Used by the pcap reader (to unwrap captured UDP datagrams) and by the sFlow decoder (sampled packet
headers). Only the fields needed for flow records are extracted.
"""
from __future__ import annotations

import ipaddress
import struct
from dataclasses import dataclass

ETH_IPV4, ETH_IPV6, ETH_VLAN, ETH_QINQ = 0x0800, 0x86DD, 0x8100, 0x88A8
PROTO_TCP, PROTO_UDP = 6, 17


class PacketError(ValueError):
    pass


@dataclass(frozen=True)
class L3L4:
    src_ip: str
    dst_ip: str
    protocol: int
    src_port: int | None
    dst_port: int | None
    payload_offset: int     # offset of the L4 payload within the buffer passed in (UDP/TCP payload)


def strip_ethernet(buf: bytes) -> tuple[int, bytes]:
    """Return (ethertype, L3 bytes) after Ethernet and any 802.1Q / QinQ tags."""
    if len(buf) < 14:
        raise PacketError("truncated Ethernet header")
    ethertype, off = struct.unpack_from("!H", buf, 12)[0], 14
    while ethertype in (ETH_VLAN, ETH_QINQ):
        if len(buf) < off + 4:
            raise PacketError("truncated VLAN tag")
        ethertype, off = struct.unpack_from("!H", buf, off + 2)[0], off + 4
    return ethertype, buf[off:]


def parse_ip(buf: bytes) -> L3L4:
    """Parse an IPv4 or IPv6 packet (by version nibble) and its TCP/UDP ports if present."""
    if not buf:
        raise PacketError("empty IP packet")
    version = buf[0] >> 4
    if version == 4:
        if len(buf) < 20:
            raise PacketError("truncated IPv4 header")
        ihl = (buf[0] & 0x0F) * 4
        if ihl < 20 or len(buf) < ihl:
            raise PacketError("bad IPv4 header length")
        proto = buf[9]
        src, dst = str(ipaddress.IPv4Address(buf[12:16])), str(ipaddress.IPv4Address(buf[16:20]))
        off = ihl
    elif version == 6:
        if len(buf) < 40:
            raise PacketError("truncated IPv6 header")
        proto = buf[6]
        src, dst = str(ipaddress.IPv6Address(buf[8:24])), str(ipaddress.IPv6Address(buf[24:40]))
        off = 40
    else:
        raise PacketError(f"not an IP packet (version {version})")
    sport = dport = None
    payload = off
    if proto in (PROTO_TCP, PROTO_UDP) and len(buf) >= off + 4:
        sport, dport = struct.unpack_from("!HH", buf, off)
        if proto == PROTO_UDP:
            payload = off + 8
        elif len(buf) >= off + 13:
            payload = off + (buf[off + 12] >> 4) * 4
    return L3L4(src, dst, proto, sport, dport, payload)
