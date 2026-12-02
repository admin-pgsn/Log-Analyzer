"""D2-05 – direct and indirect (multi-hop) link analysis.

Builds an association graph from aggregated case records:

* number --communicated_with-- number   (CDR between the two, either direction)
* number --used_imei--          IMEI     (IMEI recorded on the number's a-party records)
* number --used_imsi--          IMSI

Edges are DIRECT observations backed by record ids. Paths of length >= 2 from the
starting entity are INFERRED associations: they only say that a chain of observed
records connects the two entities.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

import networkx as nx
import psycopg

from app.cdr.repositories import cdr_repository as repo
from app.cdr.repositories.cdr_repository import CdrFilters
from app.cdr.services import label_service
from app.cdr.utils.msisdn import require_canonical

AGG_LIMIT = 200_000

CAVEATS = {
    "shared_device_identifier": (
        "Both numbers were recorded with the same device identifier (IMEI). This is an observed "
        "association only; it does not prove common ownership or use by the same person."
    ),
    "shared_sim_identifier": (
        "Both numbers were recorded with the same IMSI. Verify with operator records before drawing conclusions."
    ),
    "indirect_communication": (
        "No direct communication was observed; the entities are connected through intermediate contacts."
    ),
    "indirect_mixed": "Connected through a chain of communication and device observations.",
}
DEVICE_EDGE_CAVEAT = (
    "Identifier recorded on this number's own (a-party) CDR records; it shows observed device/SIM "
    "use, not verified subscriber identity."
)


def _annotate(entity: dict, labels: dict) -> None:
    """Add the analyst label of a number entity (never for an IMEI / IMSI)."""
    row = labels.get(entity["value"]) if entity["entity_type"] == "number" else None
    entity["analyst_label"] = row["label"] if row else None
    entity["analyst_label_note"] = row["note"] if row else None


def _persons_of_interest(entities: list[dict], direct: list[dict], inferred: list[dict], start_id: str) -> list[dict]:
    """For every labelled number other than the start: the best (direct before inferred, then shortest, then strongest)
    way it is connected to the starting entity, with its evidence. Nothing is added that the relationships do not show."""
    out: list[dict] = []
    for e in entities:
        if e["is_start"] or not e.get("analyst_label"):
            continue
        # "Direct" only when the observed edge touches the starting entity; an edge between two other entities is not
        # a link to the start (it shows up as an inferred path instead).
        mine = [(0, d) for d in direct if d["source"] == start_id and d["target"] == e["id"]] + [
            (1, i) for i in inferred if i["target"] == e["id"]]
        if not mine:
            continue
        _, rel = min(mine, key=lambda t: (t[0], t[1]["traversal_depth"], -t[1]["strength"]))
        out.append({
            "entity_id": e["id"], "value": e["value"], "analyst_label": e["analyst_label"],
            "analyst_label_note": e["analyst_label_note"], "depth": e["depth"], "observation": rel["observation"],
            "relationship_type": rel["relationship_type"], "path": rel.get("path") or [rel["source"], rel["target"]],
            "strength": rel["strength"], "supporting_record_ids": rel["supporting_record_ids"],
            "supporting_record_count": rel["supporting_record_count"], "caveat": rel.get("caveat"),
        })
    out.sort(key=lambda p: (p["depth"], p["observation"] != "direct", -p["strength"], p["value"]))
    return out


def _eid(kind: str, value: str) -> str:
    return f"{kind}:{value}"


def _merge(edge: dict | None, row: dict, max_ids: int) -> dict:
    if edge is None:
        return {
            "count": row["record_count"],
            "ids": list(row["record_ids"])[:max_ids],
            "first": row["first_observed"],
            "last": row["last_observed"],
        }
    edge["count"] += row["record_count"]
    if len(edge["ids"]) < max_ids:
        edge["ids"].extend(row["record_ids"][: max_ids - len(edge["ids"])])
    edge["first"] = min(edge["first"], row["first_observed"])
    edge["last"] = max(edge["last"], row["last_observed"])
    return edge


def build_association_graph(conn: psycopg.Connection, f: CdrFilters, max_ids: int) -> nx.Graph:
    g = nx.Graph()
    for row in repo.pair_aggregates(conn, f, AGG_LIMIT, max_ids):
        a, b = row["source"], row["target"]
        if a == b:
            continue
        u, v = _eid("number", a), _eid("number", b)
        data = g.get_edge_data(u, v)
        merged = _merge(data["agg"] if data else None, row, max_ids)
        g.add_edge(u, v, rel="communicated_with", agg=merged)
    for row in repo.device_aggregates(conn, f, max_ids):
        num = _eid("number", row["number"])
        for kind, rel in (("imei", "used_imei"), ("imsi", "used_imsi")):
            if not row[kind]:
                continue
            dev = _eid(kind, row[kind])
            data = g.get_edge_data(num, dev)
            g.add_edge(num, dev, rel=rel, agg=_merge(data["agg"] if data else None, row, max_ids))
    for node in g.nodes:
        kind, value = node.split(":", 1)
        g.nodes[node]["kind"] = kind
        g.nodes[node]["value"] = value
    return g


def _classify_path(rels: list[str]) -> str:
    if len(rels) == 2 and rels[0] == rels[1] == "used_imei":
        return "shared_device_identifier"
    if len(rels) == 2 and rels[0] == rels[1] == "used_imsi":
        return "shared_sim_identifier"
    if all(r == "communicated_with" for r in rels):
        return "indirect_communication"
    return "indirect_mixed"


def analyse_links(
    conn: psycopg.Connection,
    f: CdrFilters,
    *,
    entity: str,
    entity_type: str,
    max_depth: int,
    max_nodes: int,
    max_ids: int,
) -> dict[str, Any]:
    value = require_canonical(entity, "The starting number") if entity_type == "number" else entity.strip()
    start = _eid(entity_type, value)
    g = build_association_graph(conn, f, max_ids)
    start_entity = {"id": start, "entity_type": entity_type, "value": value, "depth": 0, "is_start": True}
    labels = label_service.labels_for(conn, f.case_id, [n for n in ([value] if entity_type == "number" else [])])
    _annotate(start_entity, labels)
    notes = [
        "Direct relationships are observed in CDR records; inferred relationships are multi-hop "
        "paths and are not evidence of a direct relationship.",
        "A shared IMEI/IMSI is an observed association, not proof of common ownership or identity.",
    ]
    if start not in g:
        notes.insert(0, "The starting entity was not observed in this case for the selected time range.")
        return {
            "start_entity": start_entity, "entities": [start_entity], "direct_relationships": [],
            "inferred_relationships": [], "persons_of_interest": [], "truncated": False, "notes": notes,
        }

    paths = nx.single_source_shortest_path(g, start, cutoff=max_depth)
    ordered = sorted(paths, key=lambda n: (len(paths[n]), n))
    truncated = len(ordered) > max_nodes
    included = ordered[:max_nodes]
    depth = {n: len(paths[n]) - 1 for n in included}
    entities = [
        {"id": n, "entity_type": g.nodes[n]["kind"], "value": g.nodes[n]["value"], "depth": depth[n],
         "is_start": n == start}
        for n in included
    ]
    labels = label_service.labels_for(conn, f.case_id, [e["value"] for e in entities if e["entity_type"] == "number"])
    for e in entities:
        _annotate(e, labels)

    direct = []
    for u, v, data in g.subgraph(included).edges(data=True):
        if min(depth[u], depth[v]) >= max_depth:
            continue  # edge between two frontier nodes – not traversed
        if depth[u] > depth[v]:
            u, v = v, u
        agg = data["agg"]
        direct.append({
            "source": u, "target": v, "relationship_type": data["rel"], "observation": "direct",
            "strength": agg["count"], "supporting_record_ids": agg["ids"],
            "supporting_record_count": agg["count"], "first_observed": agg["first"],
            "last_observed": agg["last"], "traversal_depth": depth[u] + 1,
            "caveat": DEVICE_EDGE_CAVEAT if data["rel"] in ("used_imei", "used_imsi") else None,
        })
    max_strength = max((d["strength"] for d in direct), default=1)
    for d in direct:
        d["strength_score"] = round(d["strength"] / max_strength, 3)

    # Candidate inferred paths: the shortest path to every entity at depth >= 2,
    # plus – for a starting number – every other number that shares one of its
    # IMEIs/IMSIs, even when a shorter or equal communication path also exists.
    candidates: list[list[str]] = [paths[n] for n in included if depth[n] >= 2]
    if entity_type == "number" and max_depth >= 2:
        for dev in g.neighbors(start):
            if g.nodes[dev]["kind"] in ("imei", "imsi"):
                candidates += [[start, dev, m] for m in g.neighbors(dev) if m != start]

    inferred = []
    seen: set[tuple[str, str]] = set()
    for path in candidates:
        n = path[-1]
        if n not in depth:
            continue
        edges = [g.edges[path[i], path[i + 1]] for i in range(len(path) - 1)]
        rels = [e["rel"] for e in edges]
        ids: list[str] = []
        for e in edges:
            for rid in e["agg"]["ids"]:
                if rid not in ids and len(ids) < max_ids:
                    ids.append(rid)
        firsts: list[datetime] = [e["agg"]["first"] for e in edges]
        lasts: list[datetime] = [e["agg"]["last"] for e in edges]
        rtype = _classify_path(rels)
        if (n, rtype) in seen:
            continue
        seen.add((n, rtype))
        inferred.append({
            "source": start, "target": n, "relationship_type": rtype, "observation": "inferred",
            "strength": min(e["agg"]["count"] for e in edges),
            "supporting_record_ids": ids, "supporting_record_count": sum(e["agg"]["count"] for e in edges),
            "first_observed": min(firsts), "last_observed": max(lasts),
            "traversal_depth": len(path) - 1, "path": path, "path_relationship_types": rels,
            "caveat": CAVEATS[rtype],
        })
    max_inf = max((i["strength"] for i in inferred), default=1)
    for i in inferred:
        i["strength_score"] = round(i["strength"] / max_inf, 3)
    direct.sort(key=lambda d: (d["traversal_depth"], -d["strength"]))
    inferred.sort(key=lambda d: (d["traversal_depth"], -d["strength"]))
    if truncated:
        notes.append(f"Result limited to {max_nodes} entities; narrow the time range or depth.")
    start_entity = next(e for e in entities if e["is_start"])
    return {
        "start_entity": start_entity, "entities": entities, "direct_relationships": direct,
        "inferred_relationships": inferred, "persons_of_interest": _persons_of_interest(entities, direct, inferred, start),
        "truncated": truncated, "notes": notes,
    }
