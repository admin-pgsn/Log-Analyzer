"""CDR CSV → cdr_record (format: docs/DATA_FORMATS.md §5).

The served subscriber becomes ``a_msisdn`` (E.164): the calling party for MOC/SMS_MO, the called
party for MTC/SMS_MT. Local zone-less timestamps are converted with the operator's time zone.
"""
from __future__ import annotations

from collections.abc import Iterable, Iterator

from app.ipdr.ingest import normalize as norm
from app.ipdr.ingest.base import Item, ParseContext, ParseStats, Reject, Row
from app.ipdr.ingest.parsers.csv_common import rows

COLUMNS = ["cdr_id", "record_type", "calling_number", "called_number", "imsi", "imei", "start_time",
           "duration_s", "lac", "cell_id"]
TYPES = {"MOC": ("voice", "mo"), "MTC": ("voice", "mt"), "SMS_MO": ("sms", "mo"), "SMS_MT": ("sms", "mt")}


class CdrCsvParser:
    name = "cdr_csv"
    version = "1.0.0"
    data_kind = "cdr_csv"
    target_table = "cdr_record"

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
        kind = TYPES.get(r["record_type"].strip().upper())
        if kind is None:
            raise norm.NormalizationError("invalid_record_type", f"{r['record_type']!r}")
        record_type, direction = kind
        served, other = (r["calling_number"], r["called_number"]) if direction == "mo" else \
            (r["called_number"], r["calling_number"])
        duration = norm.counter(r["duration_s"], "duration_s", norm.INT_MAX, "invalid_duration")
        return {
            "operator_id": ctx.operator_id, "record_type": record_type, "direction": direction,
            "a_msisdn": norm.msisdn_e164(served, ctx.country_code),
            "b_number": norm.b_number(other, ctx.country_code),
            "imsi": norm.imsi(r["imsi"]) if r["imsi"].strip() else None,
            "imei": norm.imei(r["imei"]) if r["imei"].strip() else None,
            "start_time": norm.ts_local(r["start_time"], "%Y%m%d%H%M%S", ctx.timezone),
            "duration_s": duration, "cell_id": r["cell_id"].strip()[:32] or None,
            "lac": r["lac"].strip()[:16] or None, "source_record_ref": f"{ref};cdr_id={r['cdr_id'][:100]}",
        }
