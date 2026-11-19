"""Parser registry: one active plugin per ingest_batches.data_kind."""
from __future__ import annotations

from app.ipdr.ingest.base import ParserPlugin
from app.ipdr.ingest.parsers.case_workbook import CaseWorkbookParser
from app.ipdr.ingest.parsers.cdr_csv import CdrCsvParser
from app.ipdr.ingest.parsers.cgnat import CgnatPbaParser
from app.ipdr.ingest.parsers.flow import FlowCaptureParser
from app.ipdr.ingest.parsers.ipdr_csv import IpdrCsvParser
from app.ipdr.ingest.parsers.pgw_cdr import PgwCdrParser
from app.ipdr.ingest.parsers.radius import RadiusDetailParser

PARSERS: dict[str, ParserPlugin] = {
    p.data_kind: p for p in (
        CgnatPbaParser(), RadiusDetailParser(), IpdrCsvParser(), CdrCsvParser(),
        FlowCaptureParser("netflow_v5", "nfv5"), FlowCaptureParser("netflow_v9", "nfv9"),
        FlowCaptureParser("ipfix", "ipfix"), FlowCaptureParser("sflow", "sflow"),
        PgwCdrParser(),                                    # SEC-20: 3GPP PGW-CDR (ASN.1 BER)
        CaseWorkbookParser(),                              # 2026-11-11: Excel case workbook (all sheets, one batch)
    )
}
FLOW_KINDS = ("netflow_v5", "netflow_v9", "ipfix", "sflow")


def parser_for(data_kind: str) -> ParserPlugin:
    try:
        return PARSERS[data_kind]
    except KeyError:
        raise ValueError(f"no parser for data kind {data_kind!r}; supported: {', '.join(sorted(PARSERS))}") from None
