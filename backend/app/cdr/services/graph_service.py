"""D2-04 – communication graph built from case CDR records."""

from __future__ import annotations

from dataclasses import replace
from typing import Any

import psycopg

from app.cdr.integrations.identity import IdentityProvider
from app.cdr.repositories import cdr_repository as repo
from app.cdr.repositories.cdr_repository import CdrFilters
from app.cdr.services import label_service
from app.cdr.utils.msisdn import require_canonical

DIRECTION_NOTE = (
    "Edges point from the originating party to the receiving party, derived from call_type "
    "relative to the a-party (served subscriber). Edges with direction_known=false come from "
    "records whose call_type has no direction (e.g. plain 'SMS') and are drawn as recorded "
    "(a_party -> b_party)."
)
IDENTITY_NOTE = (
    "Nodes are phone numbers observed in CDR records, not persons. 'served_subscriber' means the "
    "number appears as the a-party of at least one record in this case; 'counterparty_only' "
    "numbers are unknown contacts. identity_status is 'verified' only when an integrated identity "
    "provider confirms it. 'analyst_label' (suspect / associate / person_of_interest) is the analyst's own "
    "designation, not something the records prove."
)


def build_graph(
    conn: psycopg.Connection,
    base: CdrFilters,
    identity: IdentityProvider,
    *,
    focus: str | None,
    depth: int,
    min_records: int,
    max_edges: int,
    max_ids: int,
) -> dict[str, Any]:
    # A focus number must be canonical; a non-canonical one is refused (422), never widened
    # to the whole case.
    focus_norm = require_canonical(focus, "The focus number") if focus else None
    if focus_norm:
        first = replace(base, numbers_any=[focus_norm])
        rows = repo.pair_aggregates(conn, first, max_edges, max_ids)
        if depth >= 2:
            neighbours = {r["source"] for r in rows} | {r["target"] for r in rows}
            neighbours.discard(focus_norm)
            if neighbours:
                second = replace(base, numbers_any=sorted(neighbours))
                rows = rows + repo.pair_aggregates(conn, second, max_edges, max_ids)
    else:
        rows = repo.pair_aggregates(conn, base, max_edges, max_ids)

    edges: dict[str, dict] = {}
    for r in rows:
        if r["record_count"] < min_records:
            continue
        key = f"{r['source']}->{r['target']}" + ("" if r["direction_known"] else "?")
        if key in edges:
            continue
        edges[key] = {
            "id": key,
            "source": r["source"],
            "target": r["target"],
            "direction_known": r["direction_known"],
            "record_count": r["record_count"],
            "call_count": r["call_count"],
            "sms_count": r["sms_count"],
            "other_count": r["other_count"],
            "total_duration_seconds": int(r["total_duration_seconds"] or 0),
            "first_observed": r["first_observed"],
            "last_observed": r["last_observed"],
            "record_ids": r["record_ids"],
            "record_ids_truncated": r["record_count"] > len(r["record_ids"]),
        }
    edge_list = sorted(edges.values(), key=lambda e: (-e["record_count"], e["id"]))
    truncated = len(edge_list) > max_edges or len(rows) >= max_edges
    edge_list = edge_list[:max_edges]

    node_ids = sorted({e["source"] for e in edge_list} | {e["target"] for e in edge_list})
    roles = repo.party_roles(conn, base.case_id, node_ids)
    verified = identity.lookup(base.case_id, node_ids) if node_ids else {}
    labels = label_service.labels_for(conn, base.case_id, node_ids) if node_ids else {}
    in_deg: dict[str, int] = {}
    out_deg: dict[str, int] = {}
    weight: dict[str, int] = {}
    for e in edge_list:
        out_deg[e["source"]] = out_deg.get(e["source"], 0) + 1
        in_deg[e["target"]] = in_deg.get(e["target"], 0) + 1
        weight[e["source"]] = weight.get(e["source"], 0) + e["record_count"]
        weight[e["target"]] = weight.get(e["target"], 0) + e["record_count"]

    nodes = []
    for n in node_ids:
        role = roles.get(n, {})
        nodes.append({
            "id": n,
            "label": n,
            "raw_values": sorted(role.get("raw_values") or [n]),
            "is_focus": n == focus_norm,
            "observed_role": "served_subscriber" if role.get("served") else "counterparty_only",
            "identity_status": "verified" if n in verified else "unverified",
            "identity": verified.get(n),
            "record_count": weight.get(n, 0),
            "in_degree": in_deg.get(n, 0),
            "out_degree": out_deg.get(n, 0),
            "analyst_label": (labels.get(n) or {}).get("label"),
            "analyst_label_note": (labels.get(n) or {}).get("note"),
            "analyst_label_set_by": (labels.get(n) or {}).get("set_by"),
            "analyst_label_set_at": (labels.get(n) or {}).get("set_at"),
        })
    return {
        "focus_number": focus_norm,
        "nodes": nodes,
        "edges": edge_list,
        "truncated": truncated,
        "direction_note": DIRECTION_NOTE,
        "identity_note": IDENTITY_NOTE,
    }
