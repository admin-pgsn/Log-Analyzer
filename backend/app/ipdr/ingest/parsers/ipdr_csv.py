"""IPDR session CSV → ipdr_flow (format: docs/DATA_FORMATS.md §4)."""
from __future__ import annotations

from collections.abc import Iterable, Iterator

from app.ipdr.ingest import normalize as norm
from app.ipdr.ingest.base import Item, ParseContext, ParseStats, Reject, Row
from app.ipdr.ingest.parsers.csv_common import rows

COLUMNS = ["record_id", "start_time", "end_time", "subscriber_ip", "subscriber_port", "nat_ip", "nat_port",
           "dst_ip", "dst_port", "protocol", "bytes_up", "bytes_down", "packets_up", "packets_down",
           "msisdn", "imsi", "imei", "apn", "rat", "cell_id", "domain"]


class IpdrCsvParser:
    name = "ipdr_csv"
    version = "1.1.0"          # 1.1.0 (demo readiness): optional column session_type → ipdr_flow.session_type
    data_kind = "ipdr_csv"
    target_table = "ipdr_flow"

    def parse(self, lines: Iterable[str], ctx: ParseContext, stats: ParseStats) -> Iterator[Item]:
        for n, raw, r in rows(lines, COLUMNS):
            stats.received += 1
            ref = f"line:{n}"
            if r is None:
                stats.rejected += 1
                yield Reject.make(ref, "column_count", "field count differs from header", raw)
                continue
            try:
                row = self._row(r, ctx, ref)
            except norm.NormalizationError as exc:
                stats.rejected += 1
                yield Reject.make(ref, exc.code, exc.detail, raw)
                continue
            stats.parsed += 1
            yield Row(self.target_table, row)

    @staticmethod
    def _row(r: dict[str, str], ctx: ParseContext, ref: str) -> dict:
        start, end = norm.ts_iso(r["start_time"]), norm.ts_iso(r["end_time"])
        if end < start:
            raise norm.NormalizationError("end_before_start", f"end_time {r['end_time']} < start_time {r['start_time']}")
        msisdn = norm.msisdn_e164(r["msisdn"], ctx.country_code) if r["msisdn"].strip() else None
        imsi = norm.imsi(r["imsi"]) if r["imsi"].strip() else None
        imei = norm.imei(r["imei"]) if r["imei"].strip() else None
        domain = r["domain"].strip().lower() or None
        if domain and len(domain) > 253:
            raise norm.NormalizationError("invalid_domain", "longer than 253 characters")
        return {
            "operator_id": ctx.operator_id, "source_type": "prop", "session_start": start, "session_end": end,
            "subscriber_ip": norm.ip(r["subscriber_ip"], "subscriber_ip"),
            "subscriber_port": norm.port(r["subscriber_port"], "subscriber_port", optional=True),
            "nat_public_ip": norm.ip(r["nat_ip"], "nat_ip") if r["nat_ip"].strip() else None,
            "nat_public_port": norm.port(r["nat_port"], "nat_port", optional=True),
            "dst_ip": norm.ip(r["dst_ip"], "dst_ip"),
            "dst_port": norm.port(r["dst_port"], "dst_port", optional=True),
            "dst_domain": domain, "domain_source": "observed" if domain else None,
            "protocol": norm.protocol(r["protocol"]),
            "bytes_up": norm.counter(r["bytes_up"], "bytes_up"), "bytes_down": norm.counter(r["bytes_down"], "bytes_down"),
            "packets_up": norm.counter(r["packets_up"], "packets_up"),
            "packets_down": norm.counter(r["packets_down"], "packets_down"),
            "sampling_rate": 1, "msisdn": msisdn, "imsi": imsi, "imei": imei, "imeisv": None,
            "attribution": "native" if (msisdn or imsi) else "none", "attribution_ref": None,
            "session_type": (r.get("session_type") or "").strip()[:32] or None, "apn": r["apn"].strip()[:100] or None, "rat_type": r["rat"].strip()[:16] or None,
            "cell_id": r["cell_id"].strip()[:32] or None, "source_record_ref": f"{ref};record_id={r['record_id'][:100]}",
        }
