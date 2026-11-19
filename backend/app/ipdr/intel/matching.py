"""Flow ↔ indicator matching (IPDR-05; ARCHITECTURE §6.3).

* **Real-time** (``match_batch``): when a flow batch is ingested, its flows are matched against the
  *active* indicators (``valid_to IS NULL``: the current snapshot of every feed) inside the ingest
  transaction, so a batch and its matches commit together (``match_mode = 'realtime'``).
* **Retro-hunt** (``match_snapshot``): when a feed snapshot is loaded, all already-stored flows are
  matched against that snapshot's indicators (``match_mode = 'retro'``).

Matching rules: destination IP inside an ``ip``/``cidr`` indicator (``dst_ip <<= ip_network``) and
destination domain **equal** to a ``domain`` indicator (exact, lower-case), or, for an indicator written
``*.example.com`` (``match_subdomains``, SEC-23), equal to it or ending in ``.example.com``. Plain domain indicators
never expand to subdomains, to avoid false positives on shared parents; the feed or watchlist decides. ``url`` indicators are stored but not matched: flow records
carry no URL. A (flow, indicator) pair is stored once (``uq_ti_match_event_indicator``); re-running a
match is a no-op. Whether the destination was *known* bad when the flow happened is decided at query
time from the indicator's validity window.
"""
from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import text
from sqlalchemy.engine import Connection

_INSERT = """
INSERT INTO ti_match (event_id, session_start, indicator_id, category, matched_on, match_mode)
SELECT f.event_id, f.session_start, i.id, i.category, {on}, :mode
  FROM ti_indicator i JOIN ipdr_flow f ON {join}
 WHERE {where}
ON CONFLICT ON CONSTRAINT uq_ti_match_event_indicator DO NOTHING
"""
_IP = {"on": "'dst_ip'", "join": "f.dst_ip <<= i.ip_network", "kind": "i.ip_network IS NOT NULL"}
# right(...) instead of LIKE: domains may contain '_', a LIKE wildcard.
_DOMAIN = {"on": "'dst_domain'", "kind": "i.domain IS NOT NULL",
           "join": "(f.dst_domain = i.domain OR (i.match_subdomains "
                   "AND right(f.dst_domain, length(i.domain) + 1) = '.' || i.domain))"}


def _run(conn: Connection, scope: list[str], params: dict) -> dict[str, int]:
    out = {}
    for name, rule in (("dst_ip", _IP), ("dst_domain", _DOMAIN)):
        sql = _INSERT.format(on=rule["on"], join=rule["join"], where=" AND ".join([rule["kind"], *scope]))
        out[name] = conn.execute(text(sql), params).rowcount
    return out


def match_batch(conn: Connection, batch_id: uuid.UUID) -> dict[str, int]:
    """Match one ingested batch against all active indicators (real-time mode)."""
    return _run(conn, ["i.valid_to IS NULL", "f.ingest_batch_id = :batch"], {"batch": batch_id, "mode": "realtime"})


def match_snapshot(conn: Connection, snapshot_id: int, since: datetime | None = None) -> dict[str, int]:
    """Retro-hunt: match stored flows (optionally only those starting at or after ``since``)."""
    scope, params = ["i.snapshot_id = :snap"], {"snap": snapshot_id, "mode": "retro"}
    if since is not None:
        scope.append("f.session_start >= :since")
        params["since"] = since
    return _run(conn, scope, params)

