"""CGNAT port-block allocation log → nat_translation (format: docs/DATA_FORMATS.md §2).

ALLOC and RELEASE lines are paired by (private IP, public IP, port range). An allocation still open
at the end of the file is stored with ``alloc_end = NULL`` (open-ended, ARCHITECTURE §6.1). A
RELEASE with no ALLOC in the same file is rejected as ``orphan_release``: pairing across files is
not supported yet (README L-13).
"""
from __future__ import annotations

import re
from collections.abc import Iterable, Iterator

from app.ipdr.ingest import normalize as norm
from app.ipdr.ingest.base import Item, ParseContext, ParseStats, Reject, Row

LINE_RE = re.compile(
    r"^(?P<ts>\S+) (?P<dev>\S+) PBA (?P<kind>ALLOC|RELEASE) realm=(?P<realm>\S*) private=(?P<priv>\S+) "
    r"public=(?P<pub>\S+) ports=(?P<p0>\d+)-(?P<p1>\d+) proto=(?P<proto>\S+)$"
)


class CgnatPbaParser:
    name = "cgnat_pba"
    version = "1.0.1"   # 1.0.1 (SEC-18): nat_device and realm truncated to their column length (100)
    data_kind = "cgnat_log"
    target_table = "nat_translation"

    def parse(self, lines: Iterable[str], ctx: ParseContext, stats: ParseStats) -> Iterator[Item]:
        open_allocs: dict[tuple, dict] = {}
        for n, raw in enumerate(lines, start=1):
            line = raw.rstrip("\r\n")
            if not line.strip():
                continue
            stats.received += 1
            ref = f"line:{n}"
            m = LINE_RE.match(line)
            if not m:
                stats.rejected += 1
                yield Reject.make(ref, "unparseable_line", "line does not match the PBA format", line)
                continue
            try:
                t = norm.ts_iso(m["ts"])
                priv, pub = norm.ip(m["priv"], "private"), norm.ip(m["pub"], "public")
                p0, p1 = norm.port(m["p0"], "port_start"), norm.port(m["p1"], "port_end")
                if p0 > p1:
                    raise norm.NormalizationError("invalid_port", f"port range {p0}-{p1} reversed")
                proto = None if m["proto"].lower() == "any" else norm.protocol(m["proto"])
            except norm.NormalizationError as exc:
                stats.rejected += 1
                yield Reject.make(ref, exc.code, exc.detail, line)
                continue

            key = (priv, pub, p0, p1)
            if m["kind"] == "ALLOC":
                if key in open_allocs:
                    stats.rejected += 1
                    yield Reject.make(ref, "duplicate_alloc",
                                      f"block already allocated at {open_allocs[key]['source_record_ref']}", line)
                    continue
                stats.parsed += 1
                open_allocs[key] = {
                    "operator_id": ctx.operator_id, "nat_device": m["dev"][:100], "realm": m["realm"][:100] or None,
                    "private_ip": priv, "private_port": None, "public_ip": pub, "port_start": p0, "port_end": p1,
                    "protocol": proto, "alloc_start": t, "alloc_end": None, "event_kind": "pba",
                    "source_record_ref": ref,
                }
                continue

            row = open_allocs.get(key)
            if row is None:
                stats.rejected += 1
                yield Reject.make(ref, "orphan_release", "RELEASE without a matching ALLOC in this file", line)
                continue
            if t < row["alloc_start"]:
                stats.rejected += 1
                yield Reject.make(ref, "release_before_alloc", "RELEASE earlier than its ALLOC", line)
                continue
            stats.parsed += 1
            del open_allocs[key]
            row["alloc_end"] = t
            row["source_record_ref"] += f",{ref}"
            yield Row(self.target_table, row)

        for row in sorted(open_allocs.values(), key=lambda r: r["alloc_start"]):
            yield Row(self.target_table, row)
