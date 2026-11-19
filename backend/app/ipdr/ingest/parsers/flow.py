"""Flow captures (pcap of NetFlow v5 / v9, IPFIX or sFlow datagrams) → ipdr_flow (+ flow_template).

The capture is the batch's evidence file (written by the collector, or received as a file). Each
datagram is decoded; every flow record (v5/v9/IPFIX record, sFlow sample) is one *source record*
(parsed or rejected); templates are not records but are persisted to ``flow_template`` when new or
changed, so later batches and retries decode identically.

Orientation: flow records are unidirectional. The endpoint inside the operator's
``subscriber_networks`` is the subscriber: subscriber → remote counts as upload (``bytes_up``),
remote → subscriber as download (``bytes_down``). Records are stored as delivered; the two
directions of a connection are not merged (README L-18).
"""
from __future__ import annotations

import ipaddress
from collections.abc import Iterator
from datetime import datetime, timedelta, timezone
from typing import BinaryIO

from app.ipdr.flows.netflow import (
    DecodeError, FlowRecord, Issue, MemoryTemplateStore, TemplateDef, decode_ipfix, decode_v5, decode_v9,
)
from app.ipdr.flows.packet import PacketError
from app.ipdr.flows.pcap import read_pcap
from app.ipdr.flows.sflow import decode_sflow
from app.ipdr.ingest import normalize as norm
from app.ipdr.ingest.base import Item, ParseContext, ParseError, ParseStats, Reject, Row

EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)
MAX_EXCERPT_BYTES = 900     # hex-encoded, stays under the 2000-character excerpt limit


def _ts(ms: int) -> datetime:
    return EPOCH + timedelta(milliseconds=ms)


class FlowCaptureParser:
    binary = True
    version = "1.0.0"
    target_table = "ipdr_flow"

    def __init__(self, data_kind: str, source_type: str):
        self.data_kind, self.source_type = data_kind, source_type
        self.name = f"flow_{data_kind}"

    def _decode(self, payload: bytes, exporter: str, store, received_ms: int) -> list:
        if self.data_kind == "netflow_v5":
            return decode_v5(payload)
        if self.data_kind == "netflow_v9":
            return decode_v9(payload, exporter, store, received_ms)
        if self.data_kind == "ipfix":
            return decode_ipfix(payload, exporter, store, received_ms)
        return decode_sflow(payload, received_ms)

    def parse(self, stream: BinaryIO, ctx: ParseContext, stats: ParseStats) -> Iterator[Item]:
        if not ctx.subscriber_networks:
            raise ParseError("operator has no subscriber_networks configured; flows cannot be oriented "
                             "(set them with: python -m app.ingest operator-networks)")
        nets = [ipaddress.ip_network(n) for n in ctx.subscriber_networks]
        store = MemoryTemplateStore(fallback=ctx.template_lookup)
        try:
            for n, dg in enumerate(read_pcap(stream), start=1):
                received_ms = dg.ts_ns // 1_000_000
                ref = f"packet:{n}"
                try:
                    items = self._decode(dg.payload, dg.src_ip, store, received_ms)
                except (DecodeError, PacketError) as exc:
                    stats.received += 1
                    stats.rejected += 1
                    yield Reject.make(ref, "malformed_datagram", str(exc), dg.payload[:MAX_EXCERPT_BYTES].hex())
                    continue
                for item in items:
                    if isinstance(item, TemplateDef):
                        yield Row("flow_template", {
                            "operator_id": ctx.operator_id, "protocol": item.protocol, "exporter_ip": item.exporter_ip,
                            "domain_id": item.domain_id, "template_id": item.template_id,
                            "is_options": item.is_options, "fields": [list(f) for f in item.fields],
                            "received_at": _ts(item.received_ms), "source_record_ref": f"{ref};{item.ref}"})
                        continue
                    stats.received += 1
                    rref = f"{ref};{item.ref}"
                    if isinstance(item, Issue):
                        stats.rejected += 1
                        yield Reject.make(rref, item.code, item.detail, None)
                        continue
                    try:
                        row = self._row(item, nets, ctx, f"{rref};exporter={dg.src_ip}")
                    except norm.NormalizationError as exc:
                        stats.rejected += 1
                        yield Reject.make(rref, exc.code, exc.detail, None)
                        continue
                    stats.parsed += 1
                    yield Row(self.target_table, row)
        except PacketError as exc:
            raise ParseError(f"capture file is corrupt: {exc}") from None

    def _row(self, r: FlowRecord, nets, ctx: ParseContext, ref: str) -> dict:
        src, dst = ipaddress.ip_address(r.src_ip), ipaddress.ip_address(r.dst_ip)
        if any(src in n for n in nets):
            sub, sub_port, rem, rem_port, nat_ip, nat_port, upload = r.src_ip, r.src_port, r.dst_ip, r.dst_port, \
                r.nat_src_ip, r.nat_src_port, True
        elif any(dst in n for n in nets):
            sub, sub_port, rem, rem_port, nat_ip, nat_port, upload = r.dst_ip, r.dst_port, r.src_ip, r.src_port, \
                r.nat_dst_ip, r.nat_dst_port, False
        else:
            raise norm.NormalizationError("not_subscriber_traffic",
                                          f"neither {r.src_ip} nor {r.dst_ip} is in the subscriber networks")
        if r.end_ms < r.start_ms:
            raise norm.NormalizationError("end_before_start", f"flow end {r.end_ms} < start {r.start_ms}")
        if not 0 <= r.protocol <= 255:
            raise norm.NormalizationError("invalid_protocol", str(r.protocol))
        for name, value in (("octets", r.octets), ("packets", r.packets)):
            if value > norm.BIGINT_MAX:
                raise norm.NormalizationError("invalid_counter", f"{name} {value} exceeds bigint")
        if r.sampling_rate > norm.INT_MAX:
            raise norm.NormalizationError("invalid_counter", f"sampling rate {r.sampling_rate}")
        if r.time_source != "flow":
            ref += f";time={r.time_source}"
        return {
            "operator_id": ctx.operator_id, "source_type": self.source_type,
            "session_start": _ts(r.start_ms), "session_end": _ts(r.end_ms),
            "subscriber_ip": sub, "subscriber_port": sub_port, "nat_public_ip": nat_ip, "nat_public_port": nat_port,
            "dst_ip": rem, "dst_port": rem_port, "dst_domain": None, "domain_source": None, "protocol": r.protocol,
            "bytes_up": r.octets if upload else 0, "bytes_down": 0 if upload else r.octets,
            "packets_up": r.packets if upload else 0, "packets_down": 0 if upload else r.packets,
            "sampling_rate": r.sampling_rate, "msisdn": None, "imsi": None, "imei": None, "imeisv": None,
            "attribution": "none", "attribution_ref": None, "session_type": None, "apn": None, "rat_type": None,
            "cell_id": None, "source_record_ref": ref[:200],
        }
