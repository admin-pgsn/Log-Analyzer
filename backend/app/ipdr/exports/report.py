"""Case report: a short, formal end-to-end IPDR analysis report on one person for the case file (owner request
2026-11-12, E18; IPDR-11 with IPDR-04, IPDR-06, IPDR-07, IPDR-05, IPDR-09).

Export source ``case_report`` (format PDF or XLSX). For one identifier (MSISDN, IMSI or IMEI) and a period it
collects, from the same analytics as the screens:

* ``subscriber``: the customer records (name, address, ID document, operator, handset) of the identifier and of
  every other SIM seen in the same handset (``casefile.kyc_records``);
* ``identifiers``: mobile numbers, SIMs (IMSI) and handsets (IMEI) seen together, and SIM / handset changes
  (``subscriber.profile_360``);
* ``ip_addresses``: private (framed) addresses from AAA sessions and public CGNAT addresses (``profile_360``);
* ``locations``: the serving-cell areas where the phone was seen most, and the cities in time order
  (``casefile.locations``);
* ``websites``: the most visited sites (``casefile.web_history``);
* ``threats``: threat-intelligence contact by category, threat-listed sites and dark-web device artefacts;
* ``anomalies``: stored anomaly detections for the person's numbers / SIMs in the period.

The person chooses the sections (``sections``; default all); the chain of custody of the source files and the
draft certificate page are always part of the PDF. Masking: every row passes through the export's
``MaskingPolicy`` before the summary of findings is written, so a masked report never contains clear identities.
The package is signed and verified exactly like every other export (``app.exports.service``).
"""
from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from sqlalchemy import text
from sqlalchemy.engine import Connection

from app.ipdr import __version__
from app.ipdr.analytics import casefile as CF
from app.ipdr.analytics import subscriber as SUB
from app.ipdr.analytics.search import FlowSearch, _iso, _plan_flows
from app.ipdr.exports import pdf as P
from app.ipdr.exports import present as PR
from app.ipdr.ingest.identity import display_msisdn
from app.ipdr.security.masking import MaskingPolicy

SECTIONS = {
    "subscriber": "Subscriber details (customer records)",
    "identifiers": "Mobile numbers, SIM cards (IMSI) and handsets (IMEI)",
    "ip_addresses": "IP addresses used",
    "locations": "Major locations (serving-cell areas)",
    "websites": "Websites visited",
    "threats": "Malicious and suspicious activity",
    "anomalies": "Unusual behaviour (anomaly detections)",
}
NUMBER_COLUMNS = {"msisdn", "alt_msisdn", "old_msisdn", "new_msisdn"}
PAIRED = ("old_", "new_")                # old_/new_ msisdn, imsi, imei: masked like the plain field
TIME_COLUMNS = {"first_seen", "last_seen", "from", "to", "observed_at", "window_start", "window_end", "activation_date"}
A4 = (595.0, 842.0)                     # portrait
TABLE_CW = 0.56                         # glyph width estimate in tables (Helvetica digits are 0.556 em)
M = 50.0                                # page margin


class ReportError(ValueError):
    pass


def _ts(v) -> datetime:
    if isinstance(v, datetime):
        return v
    try:
        return datetime.fromisoformat(str(v).replace("Z", "+00:00"))
    except ValueError:
        raise ReportError(f"not an ISO-8601 time: {v!r}") from None


def _table(title: str, columns: list[tuple[str, str]], rows: list[dict], empty: str = "None found.") -> dict:
    return {"title": title, "columns": [c for c, _ in columns], "labels": [lbl for _, lbl in columns],
            "rows": rows, "empty": empty}


def _duration(seconds: float) -> str:
    m = int(round(seconds / 60))
    return f"{m // 60} h {m % 60:02d} min" if m >= 60 else f"{m} min"


# ============================================================================ building the report
def build(conn: Connection, p: dict, *, max_days: int) -> dict:
    """Collect the chosen sections. Returns ``{"query", "subject", "sections", "batches", "datasets"}``;
    rows are unmasked here (``mask`` applies the export's policy)."""
    allowed = {"time_from", "time_to", "msisdn", "imsi", "imei", "operator", "sections", "top_n"}
    bad = sorted(set(p) - allowed)
    if bad:
        raise ReportError(f"unknown parameters {bad}; allowed {sorted(allowed)}")
    ids = [(k, p[k]) for k in ("msisdn", "imsi", "imei") if p.get(k)]
    if len(ids) != 1:
        raise ReportError("a case report needs exactly one of msisdn, imsi, imei")
    sections = p["sections"] if "sections" in p else list(SECTIONS)
    if not isinstance(sections, list) or not sections or any(s not in SECTIONS for s in sections):
        raise ReportError(f"sections must be a non-empty list of {list(SECTIONS)}")
    sections = [s for s in SECTIONS if s in sections]             # report order, no duplicates
    top_n = p.get("top_n", 10)
    if not isinstance(top_n, int) or not 3 <= top_n <= 50:
        raise ReportError("top_n must be a whole number from 3 to 50")
    subj = SUB.Subject(_ts(p.get("time_from")), _ts(p.get("time_to")), p.get("msisdn"), p.get("imsi"), p.get("imei"),
                       p.get("operator"))
    q, key, value, oid = SUB._normalise(conn, subj, max_days)
    lo, hi = SUB._bounds(q)

    prof = SUB.profile_360(conn, subj, top_n=top_n, max_days=max_days)
    identities = prof["identities"]
    numbers = sorted({i["msisdn"] for i in identities if i["msisdn"]} | ({value} if key == "msisdn" else set()))
    imsis = sorted({i["imsi"] for i in identities if i["imsi"]} | ({value} if key == "imsi" else set()))
    imeis = sorted({i["imei"] for i in identities if i["imei"]} | ({value} if key == "imei" else set()))
    plan = _plan_flows(conn, FlowSearch(lo, hi, operator=q["operator"], **{key: value}), max_days)
    batches = {str(b) for b in conn.execute(text(f"SELECT DISTINCT ingest_batch_id FROM ({plan.branches(plan.where, False)}) f"),
                                            plan.params).scalars() if b}
    datasets = dict(prof.get("datasets") or {})
    web = CF.web_history(conn, subj, limit=1, max_days=max_days) if {"websites", "threats"} & set(sections) else None
    out: list[dict] = []

    for sec in sections:
        tables, notes = [], []
        if sec == "subscriber":
            seen, recs = set(), []
            for k, v in [(key, value)] + [("imei", i) for i in imeis if not (key == "imei" and i == value)]:
                for r in CF.kyc_records(conn, k, v, oid):
                    ident = (r["msisdn"], r["imsi"], r["imei"])
                    if ident not in seen:
                        seen.add(ident)
                        recs.append(r)
                        batches.add(r["ingest_batch_id"])
            rows = [{"subscriber_name": r["subscriber_name"], "msisdn": r["msisdn"], "imsi": r["imsi"], "imei": r["imei"],
                     # the full address in the masked field (masking keeps city and state only)
                     "subscriber_address": ", ".join(
                         [r["subscriber_address"] or ""] + [x for x in (r["city"], r["state"], r["pincode"])
                                                            if x and x not in (r["subscriber_address"] or "")]).strip(", "),
                     "id_document": r["id_document"], "connection_type": r["connection_type"],
                     "activation_date": r["activation_date"], "operator": r["operator_name"] or r["operator"],
                     "device_model": r["device_model"], "subscriber_email": r["subscriber_email"],
                     "alt_msisdn": r["alt_msisdn"]} for r in recs]
            tables.append(_table("Customer records (CAF / KYC) of the number and of every SIM used in the same handset", [
                ("subscriber_name", "Name"), ("msisdn", "Mobile number"), ("imsi", "IMSI"), ("imei", "IMEI"),
                ("subscriber_address", "Address"), ("id_document", "ID document"),
                ("connection_type", "Connection"), ("activation_date", "Activated"), ("operator", "Operator"),
                ("device_model", "Handset"), ("subscriber_email", "E-mail"), ("alt_msisdn", "Alternate number")], rows,
                "No customer record in the uploaded data.") | {"layout": "records"})
            notes.append("Customer records are as supplied by the operator; they identify who registered the SIM, "
                         "not necessarily who used it.")
        elif sec == "identifiers":
            rows = [{"msisdn": i["msisdn"], "imsi": i["imsi"], "imei": i["imei"], "first_seen": i["first_seen"],
                     "last_seen": i["last_seen"],
                     "evidence": ", ".join(f"{k.upper()} {v['count']}" for k, v in sorted(i["sources"].items()))}
                    for i in identities]
            tables.append(_table("Combinations of number, SIM and handset seen in the records", [
                ("msisdn", "Mobile number"), ("imsi", "IMSI"), ("imei", "IMEI"), ("first_seen", "First seen"),
                ("last_seen", "Last seen"), ("evidence", "Records")], rows))
            chg = [{"change": {"sim_change": "SIM change", "device_change": "Handset change"}.get(c["kind"], c["kind"]),
                    "from": c["window_from"], "to": c["window_to"],
                    **{f"{side}_{x}": c[side].get(x) for side in ("old", "new") for x in ("msisdn", "imsi", "imei")}}
                   for c in prof["changes"]]
            tables.append(_table("SIM and handset changes", [
                ("change", "Change"), ("from", "Old last seen"), ("to", "New first seen"), ("old_msisdn", "Old number"),
                ("new_msisdn", "New number"), ("old_imei", "Old IMEI"), ("new_imei", "New IMEI")], chg,
                "No change of SIM or handset in the period."))
        elif sec == "ip_addresses":
            tables.append(_table("Private (framed) IP addresses assigned to the subscriber (AAA sessions)", [
                ("framed_ip", "IP address"), ("sessions", "Sessions")],
                [{"framed_ip": x["framed_ip"], "sessions": x["sessions"]} for x in prof["aaa"]["framed_ips"]])
                | {"pdf_limit": top_n})
            tables.append(_table("Public IP addresses through carrier-grade NAT (as seen by websites)", [
                ("public_ip", "Public IP address"), ("allocations", "NAT allocations"), ("port_blocks", "Port blocks")],
                [{"public_ip": x["public_ip"], "allocations": x["allocations"], "port_blocks": ", ".join(x["port_blocks"][:6])
                  + (f" and {len(x['port_blocks']) - 6} more" if len(x["port_blocks"]) > 6 else "")}
                 for x in prof["nat"]["public_ips"]]) | {"pdf_limit": top_n})
            notes.append("A public IP address is shared by many subscribers; it identifies this person only together "
                         "with the port and the exact time (NAT resolver).")
        elif sec == "locations":
            loc = CF.locations(conn, subj, max_days=max_days)
            agg: dict[str, dict] = {}
            for st in loc["stays"]:
                a = agg.setdefault(st["site_id"] or st["site_name"], {
                    "place": st["site_name"], "city": st["city"], "state": st["state"], "stays": 0, "records": 0,
                    "seconds": 0.0, "first_seen": st["from"], "last_seen": st["to"], "coverage_m": st["coverage_m"]})
                a["stays"] += 1
                a["records"] += st["events"]
                a["seconds"] += (_ts(st["to"]) - _ts(st["from"])).total_seconds()
                a["first_seen"], a["last_seen"] = min(a["first_seen"], st["from"]), max(a["last_seen"], st["to"])
            major = sorted(agg.values(), key=lambda a: (-a["seconds"], -a["records"], a["place"]))[:top_n]
            tables.append(_table(f"Places where the phone was seen most (top {top_n} by time observed)", [
                ("place", "Place (cell site)"), ("city", "City"), ("state", "State"), ("time_observed", "Time observed"),
                ("records", "Records"), ("first_seen", "First seen"), ("last_seen", "Last seen")],
                [{**a, "time_observed": _duration(a["seconds"])} for a in major]))
            tables.append(_table("Cities in time order", [("city", "City"), ("state", "State"), ("from", "From"),
                                                          ("to", "To")], loc["cities"]))
            fast = [m for m in loc["moves"] if m["note"]]
            if fast:
                notes.append(f"{len(fast)} move(s) faster than road or rail (a flight, or the phone was off on the way).")
            notes.append(loc["caveat"])
        elif sec == "websites":
            sites = web["sites"][:top_n]
            tables.append(_table(f"Most visited websites (top {top_n} by visits)", [
                ("site", "Website"), ("visits", "Visits"), ("data", "Data"), ("first_seen", "First visit"),
                ("last_seen", "Last visit"), ("location", "Server location"), ("flag", "Threat listing")],
                [{"site": s["site"], "visits": s["visits"], "data": _mb(s["bytes_up"] + s["bytes_down"]),
                  "first_seen": s["first"], "last_seen": s["last"],
                  "location": ", ".join(x for x in (s["city"], s["country"]) if x),
                  "flag": ", ".join(s["categories"]) or "-"} for s in sites]))
            notes.append(f"{web['total']} connection(s) to {len(web['sites'])} named site(s) in the period. {CF.WEB_CAVEAT}")
            datasets.update(web.get("datasets") or {})
        elif sec == "threats":
            cats = prof["threat_intel"]
            tables.append(_table("Contact with threat-listed addresses by category", [
                ("category", "Category"), ("flows", "Connections"), ("indicators", "Listed addresses")],
                [{"category": c, "flows": v["flows"], "indicators": v["indicators"]} for c, v in sorted(cats.items())],
                "No contact with threat-listed addresses."))
            bad_sites = [s for s in web["sites"] if s["categories"]]
            tables.append(_table("Malicious or suspicious websites and addresses contacted", [
                ("site", "Website / address"), ("flag", "Category"), ("visits", "Connections"),
                ("first_seen", "First contact"), ("last_seen", "Last contact"), ("location", "Server location")],
                [{"site": s["site"], "flag": ", ".join(s["categories"]), "visits": s["visits"], "first_seen": s["first"],
                  "last_seen": s["last"], "location": ", ".join(x for x in (s["city"], s["country"]) if x)}
                 for s in bad_sites]))
            dark = [a for a in web["artefacts"] if a["is_onion"] or a["during_tor_session"]]
            tables.append(_table("Dark-web records from the seized handset", [
                ("observed_at", "Time"), ("host", "Address"), ("title", "Page title"), ("artefact_type", "Record"),
                ("tor", "During a Tor session")],
                [{"observed_at": a["observed_at"], "host": a["host"], "title": a["title"], "artefact_type": (a["artefact_type"] or "").replace("_", " ").capitalize(),
                  "tor": f"yes ({a['tor_relay']})" if a["during_tor_session"] else "no"} for a in dark],
                "No dark-web record."))
            if web["tor_sessions"]:
                notes.append(f"{web['tor_sessions']} connection(s) to Tor relays (entry to the dark web; the content is "
                             "encrypted and not visible to the operator).")
            notes.append("Threat categories come from the threat-intelligence list loaded with the case; a listing is an "
                         "indicator for investigation, not proof of an offence.")
        elif sec == "anomalies":
            rows = conn.execute(text("""
                SELECT window_start, window_end, detector, score, status, explanation, model_version FROM anomaly
                 WHERE window_start < :hi AND window_end > :lo
                   AND ((subject_type = 'msisdn' AND subject_value = ANY(:n)) OR (subject_type = 'imsi' AND subject_value = ANY(:s)))
                 ORDER BY window_start, detector"""), {"lo": lo, "hi": hi, "n": numbers, "s": imsis}).all()
            tables.append(_table("Detections by the anomaly model", [
                ("window_start", "From"), ("window_end", "To"), ("detector", "Detector"), ("score", "Score"),
                ("explanation", "What was found"), ("status", "Review status")],
                [{"window_start": _iso(r.window_start), "window_end": _iso(r.window_end), "detector": r.detector,
                  "score": round(float(r.score), 2), "explanation": r.explanation, "status": r.status} for r in rows],
                "No anomaly detection for this person in the period."))
            if rows:
                datasets["anomaly_models"] = sorted({r.model_version for r in rows})
            notes.append("Anomalies are statistical signals for review; they are not findings of fact.")
        out.append({"id": sec, "title": SECTIONS[sec], "tables": tables, "notes": notes})

    query = {**q, "sections": sections, "top_n": top_n}
    return {"query": query, "subject": {"type": key, "value": value}, "sections": out, "batches": batches,
            "datasets": datasets, "numbers": numbers, "imeis": imeis}


def _mb(n: int) -> str:
    return f"{n / 1_000_000:.1f} MB" if n >= 100_000 else f"{n / 1000:.0f} kB"


def mask(report: dict, policy: MaskingPolicy) -> dict:
    """Copy with every row (and the subject) passed through the export's masking policy."""
    subject = policy.apply({report["subject"]["type"]: report["subject"]["value"]})
    return {**report, "subject": {"type": report["subject"]["type"], "value": subject[report["subject"]["type"]]},
            "sections": [{**s, "tables": [{**t, "rows": [_mask_row(policy, r) for r in t["rows"]]} for t in s["tables"]]}
                         for s in report["sections"]]}


def _mask_row(policy: MaskingPolicy, r: dict) -> dict:
    out = policy.apply(r)
    for k, v in r.items():
        if k.startswith(PAIRED) and v is not None:
            base = k.split("_", 1)[1]
            out[k] = policy.apply({base: v})[base]
    return out


def row_count(report: dict) -> int:
    return sum(len(t["rows"]) for s in report["sections"] for t in s["tables"])


def cell(column: str, v) -> str:
    """Display value: numbers as +91 XXXXX XXXXX, times in IST, lists joined."""
    if v is None or v == "":
        return "-"
    if column in NUMBER_COLUMNS and isinstance(v, str):
        return display_msisdn(v) or v
    if column in TIME_COLUMNS and isinstance(v, str):
        if len(v) == 10:                                          # a date (activation)
            return f"{v[8:10]}-{v[5:7]}-{v[:4]}"
        return PR.ist(v)
    if isinstance(v, (list, dict)):
        return json.dumps(v, ensure_ascii=False)
    return str(v)


ID_LABEL = {"msisdn": "Mobile number", "imsi": "IMSI", "imei": "IMEI"}


def findings(report: dict) -> list[str]:
    """Summary of findings, written from the (already masked) rows."""
    out = []
    by = {s["id"]: s for s in report["sections"]}
    if "subscriber" in by:
        rows = by["subscriber"]["tables"][0]["rows"]

        def who(r):
            return (f"{cell('x', r['subscriber_name'])} ({cell('msisdn', r['msisdn'])}), {cell('x', r['subscriber_address'])}, "
                    f"operator {cell('x', r['operator'])}")
        if not rows:
            out.append("No customer record for this identifier is in the uploaded data.")
        elif report["subject"]["type"] == "imei":
            out.append(f"The handset was used with {len(rows)} SIM(s), registered to: " + "; ".join(who(r) for r in rows) + ".")
        else:
            out.append(f"The {ID_LABEL[report['subject']['type']].lower()} is registered to {who(rows[0])}.")
            if rows[1:]:
                out.append("The same handset was also used with SIM(s) registered to "
                           + "; ".join(f"{cell('x', r['subscriber_name'])} ({cell('msisdn', r['msisdn'])})" for r in rows[1:]) + ".")
    if "identifiers" in by:
        rows = by["identifiers"]["tables"][0]["rows"]
        nums = sorted({cell("msisdn", r["msisdn"]) for r in rows if r["msisdn"]})
        imeis = sorted({cell("x", r["imei"]) for r in rows if r["imei"]})
        out.append(f"Seen with {len(nums)} mobile number(s) ({', '.join(nums) or '-'}) and {len(imeis)} handset(s) "
                   f"(IMEI {', '.join(imeis) or '-'}).")
        changes = by["identifiers"]["tables"][1]["rows"]
        if changes:
            out.append(f"{len(changes)} SIM or handset change(s), the first at {cell('to', changes[0]['to'])}.")
    if "ip_addresses" in by:
        priv, pub = by["ip_addresses"]["tables"][0]["rows"], by["ip_addresses"]["tables"][1]["rows"]
        def some(rs, k):
            return ", ".join(cell("x", r[k]) for r in rs[:3]) + (f" and {len(rs) - 3} more" if len(rs) > 3 else "")
        out.append(f"Used {len(priv)} private IP address(es) ({some(priv, 'framed_ip')}) behind {len(pub)} public "
                   f"address(es) ({some(pub, 'public_ip')}).")
    if "locations" in by:
        major, cities = by["locations"]["tables"][0]["rows"], by["locations"]["tables"][1]["rows"]
        if major:
            out.append("Seen most at " + "; ".join(f"{r['place']}, {r['city']} ({r['time_observed']})" for r in major[:3]) + ".")
        if cities:
            out.append("Cities in order: " + " -> ".join(r["city"] for r in cities) + ".")
    if "websites" in by:
        sites = by["websites"]["tables"][0]["rows"]
        if sites:
            out.append("Most visited websites: " + ", ".join(f"{r['site']} ({r['visits']})" for r in sites[:5]) + ".")
    if "threats" in by:
        cats, bad, dark = (t["rows"] for t in by["threats"]["tables"])
        if cats:
            out.append("Contact with threat-listed addresses: " + ", ".join(f"{r['category']} ({r['flows']} connections)"
                                                                         for r in cats) + ".")
            named = [r["site"] for r in bad if "(" not in r["site"]][:4]
            if named:
                out.append("Malicious or suspicious sites contacted include " + ", ".join(named) + ".")
        else:
            out.append("No contact with threat-listed addresses was found.")
        if dark:
            out.append(f"{len(dark)} dark-web (.onion) record(s) on the seized handset, "
                       f"{sum(1 for r in dark if r['tor'].startswith('yes'))} during a Tor session seen by the operator.")
    if "anomalies" in by:
        rows = by["anomalies"]["tables"][0]["rows"]
        kinds = sorted({r["detector"] for r in rows})
        out.append(f"{len(rows)} anomaly detection(s)" + (f": {', '.join(kinds)}." if kinds else "."))
    return out


def glance(report: dict, case_ref: str) -> list[tuple[str, str]]:
    """'Subject at a glance' for page 1: the key facts an officer asks first (from the already masked rows)."""
    by = {s["id"]: s for s in report["sections"]}
    na = "not included in this report"
    t = report["subject"]["type"]
    out = [("Case ID", case_ref),
           ("Subject", f"{ID_LABEL[t]} {cell('msisdn' if t == 'msisdn' else 'x', report['subject']['value'])}")]

    def rows(sec, i=0):
        return by[sec]["tables"][i]["rows"] if sec in by else None

    def more(n, shown):
        return f" (and {n - shown} more)" if n > shown else ""

    sub = rows("subscriber")
    if sub is None:
        out += [("Subscriber name", na), ("Registered address", na)]
    elif not sub:
        out += [("Subscriber name", "no customer record in the uploaded data")]
    else:
        out.append(("Subscriber name", "; ".join(f"{cell('x', r['subscriber_name'])} ({cell('msisdn', r['msisdn'])})" for r in sub)))
        out.append(("Registered address", "; ".join(f"{cell('x', r['subscriber_name'])}: {cell('x', r['subscriber_address'])}"
                                                    for r in sub)))
    ids = rows("identifiers")
    if ids is not None:
        nums = sorted({cell("msisdn", r["msisdn"]) for r in ids if r["msisdn"]})
        imeis = sorted({cell("x", r["imei"]) for r in ids if r["imei"]})
        out.append(("Mobile number(s)", ", ".join(nums) or "-"))
        models = sorted({cell("x", r["device_model"]) for r in (sub or []) if r.get("device_model")})
        out.append(("Handset (IMEI)", ", ".join(imeis) + (f" - {', '.join(models)}" if models else "") if imeis else "-"))
    ips = rows("ip_addresses")
    if ips is None:
        out += [("Private IP address(es)", na), ("Public IP address(es)", na)]
    else:
        pub = rows("ip_addresses", 1)
        out.append(("Private IP address(es)", (", ".join(cell("x", r["framed_ip"]) for r in ips[:3]) + more(len(ips), 3)) or "-"))
        out.append(("Public IP address(es)", (", ".join(cell("x", r["public_ip"]) for r in pub[:3]) + more(len(pub), 3)) or "-"))
    loc = rows("locations")
    if loc is None:
        out.append(("Frequent locations", na))
    else:
        out.append(("Frequent locations", "; ".join(f"{r['place']}, {r['city']} ({r['time_observed']})" for r in loc[:3]) or "-"))
        cities = rows("locations", 1)
        if cities:
            out.append(("Cities in order", " -> ".join(r["city"] for r in cities)))
    web = rows("websites")
    out.append(("Regular websites", na if web is None else
                (", ".join(f"{r['site']} ({r['visits']} visits)" for r in web[:5]) or "-")))
    if "threats" in by:
        cats, bad, dark = (x["rows"] for x in by["threats"]["tables"])
        out.append(("Malicious / suspicious contact",
                    "; ".join(f"{r['category']} ({r['flows']})" for r in cats) or "none found"))
        named = [r["site"] for r in bad][:5]
        if named:
            out.append(("Flagged sites / addresses", ", ".join(named) + more(len(bad), 5)))
        out.append(("Dark-web records", f"{len(dark)} on the seized handset" if dark else "none"))
    else:
        out.append(("Malicious / suspicious contact", na))
    an = rows("anomalies")
    if an is not None:
        out.append(("Anomaly detections", f"{len(an)}" + (f" ({', '.join(sorted({r['detector'] for r in an}))})" if an else "")))
    return out


# ============================================================================ PDF (A4 portrait, flowing layout)
class _Flow:
    def __init__(self, doc: P.PdfDocument):
        self.doc, self.y = doc, 0.0
        self.w, self.h = A4
        self.page()

    def page(self):
        self.doc.new_page()
        self.y = self.h - 64

    def need(self, height: float):
        if self.y - height < M + 20:
            self.page()

    def wrap(self, s: str, width: float, size: float, cw: float = P.CHAR_W) -> list[str]:
        per = max(4, int(width / (size * cw)))
        lines = []
        for para in str(s).split("\n"):
            cur = ""
            for wd in para.split(" "):
                while len(wd) > per:                                  # long tokens (hashes, URLs)
                    if cur:
                        lines.append(cur)
                        cur = ""
                    lines.append(wd[:per])
                    wd = wd[per:]
                if not cur:
                    cur = wd
                elif len(cur) + 1 + len(wd) <= per:
                    cur = cur + " " + wd
                else:
                    lines.append(cur)
                    cur = wd
            lines.append(cur)
        return lines

    def para(self, s: str, size: float = 9, bold: bool = False, indent: float = 0, gap: float = 3):
        for line in self.wrap(s, self.w - 2 * M - indent, size):
            self.need(size * 1.45)
            self.doc.text(M + indent, self.y, line, size=size, bold=bold)
            self.y -= size * 1.45
        self.y -= gap

    def heading(self, s: str, size: float = 12):
        self.need(120)                                                  # never a heading alone at the page foot
        self.y -= 6
        self.doc.text(M, self.y, s, size=size, bold=True)
        self.y -= 5
        self.doc.rule(M, self.y, self.w - M, 0.8)
        self.y -= size * 1.3

    def kv(self, pairs: list[tuple[str, str]], key_w: float = 150, size: float = 9):
        for k, v in pairs:
            lines = self.wrap(v, self.w - 2 * M - key_w, size)
            self.need(size * 1.5 * len(lines))
            self.doc.text(M, self.y, k, size=size, bold=True)
            for line in lines:
                self.doc.text(M + key_w, self.y, line, size=size)
                self.y -= size * 1.5
        self.y -= 4

    def table(self, t: dict, size: float = 7.5):
        cols, labels = t["columns"], t["labels"]
        self.need(size * 6)
        self.doc.text(M, self.y, t["title"], size=size + 1.5, bold=True)
        self.y -= size * 1.9
        if not t["rows"]:
            self.doc.text(M + 8, self.y, t["empty"], size=size)
            self.y -= size * 2.2
            return
        if t.get("layout") == "records":
            for i, r in enumerate(t["rows"], start=1):
                self.need(size * 8)
                self.doc.text(M + 4, self.y, f"Record {i} of {len(t['rows'])}", size=size + 0.5, bold=True)
                self.y -= size * 1.6
                self.kv([(lbl, cell(c, r.get(c))) for c, lbl in zip(cols, labels)], key_w=120, size=size + 0.5)
            return
        limit = t.get("pdf_limit")
        more = len(t["rows"]) - limit if limit and len(t["rows"]) > limit else 0
        # times: "(IST)" once in the column heading instead of in every cell
        timed = [c in TIME_COLUMNS and c != "activation_date" for c in cols]
        labels = [f"{lbl} (IST)" if tm else lbl for lbl, tm in zip(labels, timed)]
        rows = [[cell(c, r.get(c)).removesuffix(" IST") if tm else cell(c, r.get(c)) for c, tm in zip(cols, timed)]
                for r in (t["rows"][:limit] if more else t["rows"])]
        usable = self.w - 2 * M
        lens = [max([len(lbl)] + [len(r[i]) for r in rows]) for i, lbl in enumerate(labels)]
        longest = [max([len(x) for x in lbl.split()] + [len(x) for r in rows for x in r[i].split()] or [4])
                   for i, lbl in enumerate(labels)]
        # short values (numbers, IMSI, states, IST times) stay on one line; long words are kept whole up to 26 characters
        weights = [max(min(max(n, 5), 34), min(lw + 2, 26), n + 1 if n <= 24 else 0) for n, lw in zip(lens, longest)]
        widths = [usable * wgt / sum(weights) for wgt in weights]

        def header():
            x = M
            hl = [self.wrap(lbl, w - 4, size, TABLE_CW) for lbl, w in zip(labels, widths)]
            for lines, w in zip(hl, widths):
                for j, line in enumerate(lines):
                    self.doc.text(x, self.y - j * size * 1.3, line, size=size, bold=True)
                x += w
            self.y -= size * 1.3 * max(len(x_) for x_ in hl)
            self.doc.rule(M, self.y + size * 0.5, self.w - M, 0.5)
            self.y -= size * 0.6

        header()
        pad = 4.0                                                     # space between rows (the rule sits in it)
        for r in rows:
            wrapped = [self.wrap(v, w - 4, size, TABLE_CW) for v, w in zip(r, widths)]
            n_lines = max(len(x_) for x_ in wrapped)
            hgt = size * 1.3 * n_lines + pad
            if self.y - hgt < M + 20:
                self.page()
                self.doc.text(M, self.y, t["title"] + " (continued)", size=size + 1.5, bold=True)
                self.y -= size * 1.9
                header()
            x = M
            for lines, w in zip(wrapped, widths):
                for j, line in enumerate(lines):
                    self.doc.text(x, self.y - j * size * 1.3, line, size=size)
                x += w
            # below the last line's descenders (0.25 size) and above the next row's capitals (0.72 size)
            self.doc.rule(M, self.y - size * 1.3 * (n_lines - 1) - size * 0.3 - pad / 2, self.w - M, 0.15)
            self.y -= hgt
        if more:
            self.doc.text(M, self.y, f"... and {more} more ({len(t['rows'])} in total; the full list is in the XLSX "
                                     "report and on the Subscriber screen)", size=size)
            self.y -= size * 1.5
        self.y -= size * 1.4


def write_pdf(d: Path, report: dict, cust: list[dict], meta: dict, case_title: str) -> list[str]:
    created = datetime.fromisoformat(meta["created_at"].replace("Z", "+00:00"))
    doc = P.PdfDocument(f"IPDR analysis report - case {meta['case_ref']}", author=meta["created_by"],
                        subject=f"Case {meta['case_ref']} - IPDR analysis report", keywords="IPDR; case report; IPDR-11",
                        created=created, size=A4)
    w, h = A4
    mark = "identities masked" if meta["masked"] else "identities shown in full"
    doc.header_fn = lambda i, n: [                                # E20 (owner): no page header, footer only
        ("rule", M, 36, w - M, 0.3),
        ("text", M, 24, f"IPDR ANALYSIS REPORT  |  Case ID {meta['case_ref']}", 7, True)]   # E19 (owner): footer
    f = _Flow(doc)
    q = report["query"]
    f.y -= 6
    f.doc.text(M, f.y, "IPDR ANALYSIS REPORT", size=18, bold=True)
    f.y -= 22
    f.doc.text(M, f.y, f"Case ID: {meta['case_ref']}", size=12.5, bold=True)
    f.y -= 16
    if case_title:
        f.para(case_title, size=9.5, gap=4)
    f.para(f"Report no. {meta['export_id'][:8].upper()}  |  Prepared on {PR.ist(meta['created_at'])}  |  "
           f"Period examined {PR.ist(q['time_from'])} to {PR.ist(q['time_to'])}", size=8, gap=6)
    f.heading("Subject at a glance", 11)
    f.kv(glance(report, meta["case_ref"]), key_w=160)
    f.heading("Report particulars", 11)
    f.kv([("Report number", meta["export_id"]),
          ("Case ID", meta["case_ref"]),
          ("Subject of the report", f"{ID_LABEL[report['subject']['type']]} "
                                    f"{cell('msisdn' if report['subject']['type'] == 'msisdn' else 'x', report['subject']['value'])}"),
          ("Period examined", f"{PR.ist(q['time_from'])} to {PR.ist(q['time_to'])}"),
          ("Sections included", "; ".join(f"{i + 1}. {s['title']}" for i, s in enumerate(report["sections"]))),
          ("Prepared by", meta["created_by"]),
          ("Prepared on", PR.ist(meta["created_at"])),
          ("Purpose", meta["justification"]),
          ("Addressed to", meta["recipient"] or "-"),
          ("Identity display", mark),
          ("Source records", f"{len(cust)} uploaded file(s) under chain of custody (section "
                             f"{len(report['sections']) + 1})")])
    f.heading("Summary of findings", 11)
    for i, line in enumerate(findings(report), start=1):
        f.para(f"{i}.  {line}", size=9, indent=0, gap=2)
    for i, s in enumerate(report["sections"], start=1):
        f.heading(f"{i}. {s['title']}")
        for t in s["tables"]:
            f.table(t)
        for n in s["notes"]:
            f.para(f"Note: {n}", size=7.5, gap=2)
    k = len(report["sections"]) + 1
    f.heading(f"{k}. Sources of evidence and chain of custody")
    f.table({"title": "Uploaded files the findings are drawn from", "columns": ["original_filename", "data_kind",
             "sha256", "received_by", "received_at", "records"],
             "labels": ["File", "Kind", "SHA-256 of the file as received", "Received by", "Received", "Records"],
             "rows": [{"original_filename": c["original_filename"], "data_kind": c["data_kind"], "sha256": c["sha256"],
                       "received_by": c["received_by"], "received_at": PR.ist(c["received_at"]),
                       "records": c["records_parsed"]} for c in cust], "empty": "No source file."})
    f.heading(f"{k + 1}. Integrity and verification")
    f.para(f"This report is part of a signed export package. Every file of the package is listed with its SHA-256 hash in "
           f"manifest.json, and the manifest is signed with Ed25519 (key fingerprint {meta['key_fingerprint']}). Anyone "
           f"holding the public key (signing_key.pub.pem) can check that no file was changed after export (Exports > "
           f"Verify, or python -m app.exports verify {meta['export_id']}).", size=8.5)
    f.heading(f"{k + 2}. Notes and limitations")
    for n in ["Locations are serving-cell areas, not GPS positions; IP geolocation of servers is approximate.",
              "Operators record the website (domain), not the page; encrypted traffic hides page addresses.",
              "All findings are drawn from the uploaded records only; records missing from the upload are not reflected.",
              "This document was produced by a prototype system; it is an analysis aid for the investigating officer and "
              "does not by itself establish admissibility in court."]:
        f.para(f"-  {n}", size=8.5, gap=1)
    f.y -= 16
    f.need(70)
    f.para("Examined and prepared by:", size=9, bold=True, gap=14)
    f.para("Name: ______________________________     Designation: ______________________________", size=9, gap=12)
    f.para("Signature: __________________________     Date: ____________     Place: ____________________", size=9)
    f.page()                                                       # draft certificate (SEC-D2), legal review pending
    for text_, size, bold in PR.certificate_lines({**meta, "source_type": "case_report"}, q, cust, report["datasets"]):
        f.para(text_, size=size, bold=bold, gap=2)
    (d / "report.pdf").write_bytes(doc.to_bytes())
    return ["report.pdf"]


# ============================================================================ XLSX (one sheet per table)
def write_xlsx(d: Path, report: dict, cust: list[dict], meta: dict, case_title: str) -> list[str]:
    wb = Workbook()
    bold, head = Font(bold=True), PatternFill("solid", fgColor="DCE6F1")

    def safe(v):
        """Plain text, never a formula (as the CSV guard): '=', '@', or '+'/'-' not followed by a digit."""
        if isinstance(v, str) and v and v != "-" and (v[0] in "=@" or (v[0] in "+-" and not v[1:2].isdigit())):
            return "'" + v
        return v

    ws = wb.active
    ws.title = "Report"
    q = report["query"]
    ws.append(["IPDR ANALYSIS REPORT"])
    ws["A1"].font = Font(bold=True, size=14)
    for k, v in [("Case ID", f"{meta['case_ref']} - {case_title}"), ("Report number", meta["export_id"]),
                 ("Subject", f"{ID_LABEL[report['subject']['type']]} {cell('msisdn' if report['subject']['type'] == 'msisdn' else 'x', report['subject']['value'])}"),
                 ("Period examined", f"{PR.ist(q['time_from'])} to {PR.ist(q['time_to'])}"),
                 ("Prepared by", meta["created_by"]), ("Prepared on", PR.ist(meta["created_at"])),
                 ("Purpose", meta["justification"]), ("Addressed to", meta["recipient"] or "-"),
                 ("Identity display", "masked" if meta["masked"] else "shown in full"),
                 ("Sections", ", ".join(s["title"] for s in report["sections"]))]:
        ws.append([k, safe(v)])
        ws.cell(ws.max_row, 1).font = bold
    ws.append([])
    ws.append(["Subject at a glance"])
    ws.cell(ws.max_row, 1).font = bold
    for k, v in glance(report, meta["case_ref"]):
        ws.append([k, safe(v)])
        ws.cell(ws.max_row, 1).font = bold
    ws.append([])
    ws.append(["Summary of findings"])
    ws.cell(ws.max_row, 1).font = bold
    for i, line in enumerate(findings(report), start=1):
        ws.append([i, safe(line)])
    ws.column_dimensions["A"].width = 22
    ws.column_dimensions["B"].width = 120
    used = {"Report"}
    for i, s in enumerate(report["sections"], start=1):
        for j, t in enumerate(s["tables"], start=1):
            name = f"{i}.{j} {t['title']}"[:31].rstrip()
            for ch in "[]:*?/\\":
                name = name.replace(ch, " ")
            while name in used:
                name = name[:28] + str(len(used))
            used.add(name)
            sh = wb.create_sheet(name)
            sh.append([t["title"]])
            sh["A1"].font = bold
            sh.append(t["labels"])
            for c in sh[2]:
                c.font, c.fill = bold, head
            for r in t["rows"]:
                sh.append([safe(cell(c, r.get(c))) for c in t["columns"]])
            if not t["rows"]:
                sh.append([t["empty"]])
            for k, _ in enumerate(t["labels"], start=1):
                sh.column_dimensions[sh.cell(2, k).column_letter].width = 24
            sh.freeze_panes = "A3"
    cs = wb.create_sheet("Custody")
    cols = ["original_filename", "data_kind", "sha256", "received_by", "received_at", "records_parsed", "batch_id"]
    cs.append(cols)
    for c in cs[1]:
        c.font, c.fill = bold, head
    for c in cust:
        cs.append([safe(PR.ist(c[k]) if k == "received_at" else c[k]) for k in cols])
    for row in wb.worksheets:
        for r in row.iter_rows():
            for c in r:
                c.alignment = Alignment(vertical="top", wrap_text=isinstance(c.value, str) and len(c.value) > 40)
    wb.properties.title = f"IPDR analysis report {meta['export_id']}"
    wb.properties.creator = "IPDR Analysis Module 3 (prototype)"
    wb.properties.created = created = datetime.fromisoformat(meta["created_at"].replace("Z", "+00:00")).replace(tzinfo=None)
    wb.properties.modified = created
    wb.save(d / "report.xlsx")
    return ["report.xlsx"]


__all__ = ["SECTIONS", "ReportError", "build", "mask", "findings", "glance", "row_count", "write_pdf", "write_xlsx", "__version__"]
