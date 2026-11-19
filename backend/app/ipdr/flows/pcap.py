"""Classic libpcap files: write captured UDP datagrams as evidence, read them back for decoding.

Written files use LINKTYPE_RAW (101): every record is an IPv4 packet (header + UDP header + the
datagram exactly as received), with the receive time in microseconds. They open in Wireshark and
tcpdump. The reader also accepts LINKTYPE_ETHERNET (1) captures, e.g. public sample files, and both
byte orders.
"""
from __future__ import annotations

import ipaddress
import struct
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from typing import BinaryIO

from app.ipdr.flows.packet import ETH_IPV4, ETH_IPV6, PROTO_UDP, PacketError, parse_ip, strip_ethernet

MAGIC_US = 0xA1B2C3D4
LINKTYPE_ETHERNET, LINKTYPE_RAW = 1, 101
SNAPLEN = 65535


@dataclass(frozen=True)
class Datagram:
    ts_ns: int            # receive time, ns since epoch (stored with µs precision in the file)
    src_ip: str
    src_port: int
    dst_ip: str
    dst_port: int
    payload: bytes


def _checksum(header: bytes) -> int:
    total = sum(struct.unpack(f"!{len(header) // 2}H", header))
    while total >> 16:
        total = (total & 0xFFFF) + (total >> 16)
    return ~total & 0xFFFF


def _ipv4_udp(d: Datagram) -> bytes:
    udp_len = 8 + len(d.payload)
    total = 20 + udp_len
    if total > 65535:
        raise ValueError("datagram too large for IPv4")
    hdr = struct.pack("!BBHHHBBH4s4s", 0x45, 0, total, 0, 0x4000, 64, PROTO_UDP, 0,
                      ipaddress.IPv4Address(d.src_ip).packed, ipaddress.IPv4Address(d.dst_ip).packed)
    hdr = hdr[:10] + struct.pack("!H", _checksum(hdr)) + hdr[12:]
    return hdr + struct.pack("!HHHH", d.src_port, d.dst_port, udp_len, 0) + d.payload


def write_pcap(fh: BinaryIO, datagrams: Iterable[Datagram]) -> int:
    fh.write(struct.pack("<IHHiIII", MAGIC_US, 2, 4, 0, 0, SNAPLEN, LINKTYPE_RAW))
    n = 0
    for d in datagrams:
        pkt = _ipv4_udp(d)
        us = d.ts_ns // 1000
        fh.write(struct.pack("<IIII", us // 1_000_000, us % 1_000_000, len(pkt), len(pkt)))
        fh.write(pkt)
        n += 1
    return n


def read_pcap(fh: BinaryIO) -> Iterator[Datagram]:
    """Yield the UDP datagrams in a capture; non-UDP packets are skipped, malformed ones raise PacketError."""
    head = fh.read(24)
    if len(head) < 24:
        raise PacketError("not a pcap file (short global header)")
    magic_le = struct.unpack("<I", head[:4])[0]
    if magic_le == MAGIC_US:
        endian, ns = "<", False
    elif magic_le == 0xD4C3B2A1:
        endian, ns = ">", False
    elif magic_le == 0xA1B23C4D:
        endian, ns = "<", True
    elif magic_le == 0x4D3CB2A1:
        endian, ns = ">", True
    else:
        raise PacketError("not a pcap file (bad magic); pcapng is not supported")
    linktype = struct.unpack(endian + "I", head[20:24])[0] & 0x0FFFFFFF
    if linktype not in (LINKTYPE_RAW, LINKTYPE_ETHERNET):
        raise PacketError(f"unsupported pcap link type {linktype}")
    while True:
        rec = fh.read(16)
        if not rec:
            return
        if len(rec) < 16:
            raise PacketError("truncated pcap record header")
        sec, frac, incl, _orig = struct.unpack(endian + "IIII", rec)
        data = fh.read(incl)
        if len(data) < incl:
            raise PacketError("truncated pcap record")
        if linktype == LINKTYPE_ETHERNET:
            ethertype, data = strip_ethernet(data)
            if ethertype not in (ETH_IPV4, ETH_IPV6):
                continue
        ip = parse_ip(data)
        if ip.protocol != PROTO_UDP or ip.src_port is None:
            continue
        ts_ns = sec * 1_000_000_000 + (frac if ns else frac * 1000)
        udp_len = struct.unpack_from("!H", data, ip.payload_offset - 4)[0]   # bounds the payload (ignores L2 padding)
        if udp_len < 8 or ip.payload_offset - 8 + udp_len > len(data):
            raise PacketError("bad UDP length")
        payload = data[ip.payload_offset:ip.payload_offset - 8 + udp_len]
        yield Datagram(ts_ns, ip.src_ip, ip.src_port, ip.dst_ip, ip.dst_port, payload)
