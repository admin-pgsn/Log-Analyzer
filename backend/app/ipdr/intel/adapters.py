"""Importers for public threat-intelligence formats (SEC-24, IPDR-05/06).

Each adapter turns a provider's file into rows of the feed format (``feeds.COLUMNS``), which then go through the
normal validated, versioned snapshot load (``feeds.load_feed_data``). The snapshot keeps the SHA-256 of the
**original** file, so the same download is never loaded twice, and the audit entry records the format, the number of
source lines, and what was skipped and why. Gzip-compressed files are accepted.

Formats (as published by the providers; checked against downloads, README §H SEC-24):

* ``tor_exit_list``: Tor Project bulk exit list (``https://check.torproject.org/torbulkexitlist``): one address per
  line → ``tor_exit``.
* ``feodo_csv``: abuse.ch Feodo Tracker botnet C2 IP blocklist CSV (``ipblocklist.csv``): ``#`` comment lines, then
  ``first_seen_utc,dst_ip,dst_port,c2_status,last_online,malware`` → ``c2``; one indicator per IP (several ports
  merge), score 90 while any row is ``online``, else 75.
* ``threatfox_csv``: abuse.ch ThreatFox IOC CSV export: ``first_seen_utc,ioc_id,ioc_value,ioc_type,threat_type,
  fk_malware,malware_alias,malware_printable,last_seen_utc,confidence_level,reference,tags,anonymous,reporter``.
  ``ip:port`` → ``ip``, ``domain`` → ``domain``, ``url`` → ``url`` (stored, not matched); hashes are skipped.
  ``botnet_cc`` → ``c2`` (score 85), ``payload_delivery`` → ``malicious`` (70), others → ``malicious`` (60);
  confidence = ``confidence_level``.
* ``spamhaus_drop``: Spamhaus DROP/EDROP, text (``1.10.16.0/20 ; SBL256894``, ``;`` comments) or JSON lines
  (``{"cidr": "1.10.16.0/20", "sblid": …}``) → ``malicious`` networks, score 80.
* ``ip_list``: any list with one IP, CIDR network or domain per line (``#`` / ``;`` comments, trailing comments),
  e.g. VPN provider ranges; the category is required (``--category``), score and confidence default to 50 / 70.
"""
from __future__ import annotations

import csv
import gzip
import hashlib
import io
import ipaddress
import json
from dataclasses import dataclass, field
from datetime import datetime, timezone

from app.ipdr.intel.feeds import COLUMNS, DOMAIN_RE, FeedError
from app.ipdr.models.intel import TI_CATEGORIES

UTC = timezone.utc
FORMATS = ("tor_exit_list", "feodo_csv", "threatfox_csv", "spamhaus_drop", "ip_list")


@dataclass
class Converted:
    format: str
    source_sha256: str
    source_bytes: int
    lines: int
    rows: list[dict]
    skipped: dict[str, int] = field(default_factory=dict)
    merged: int = 0

    def info(self) -> dict:
        return {"format": self.format, "sha256": self.source_sha256, "bytes": self.source_bytes, "lines": self.lines,
                "indicators": len(self.rows), "merged_duplicates": self.merged, "skipped": self.skipped}

    def feed_bytes(self) -> bytes:
        out = io.StringIO()
        w = csv.DictWriter(out, fieldnames=COLUMNS, lineterminator="\n")
        w.writeheader()
        w.writerows(self.rows)
        return out.getvalue().encode("utf-8")


def _text(raw: bytes) -> str:
    if raw[:2] == b"\x1f\x8b":
        try:
            raw = gzip.decompress(raw)
        except (OSError, EOFError) as exc:
            raise FeedError(f"broken gzip file: {exc}") from None
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise FeedError("file must be UTF-8 (or gzip-compressed UTF-8)") from None
    if text.lstrip()[:15].lower().startswith(("<!doctype html", "<html")):
        raise FeedError("the file is an HTML page, not a feed: the download probably failed (error page or login)")
    return text


def _ts(value: str) -> str:
    """Provider UTC timestamps ``YYYY-MM-DD HH:MM:SS`` → ISO with offset; empty when absent or unparseable."""
    v = (value or "").strip()
    if not v:
        return ""
    try:
        t = datetime.fromisoformat(v.replace("Z", "+00:00"))
    except ValueError:
        return ""
    return (t if t.tzinfo else t.replace(tzinfo=UTC)).astimezone(UTC).isoformat()


def classify(value: str) -> tuple[str, str] | None:
    """(type, normalised value) for an IP, CIDR network or domain; None if it is none of them."""
    v = value.strip().lower().rstrip(".")
    try:
        return "ip", str(ipaddress.ip_address(v))
    except ValueError:
        pass
    if "/" in v:
        try:
            return "cidr", str(ipaddress.ip_network(v, strict=True))
        except ValueError:
            return None
    if v.startswith("*."):
        return ("domain", v) if DOMAIN_RE.fullmatch(v[2:]) and len(v) <= 255 else None
    return ("domain", v) if DOMAIN_RE.fullmatch(v) and len(v) <= 253 else None


class _Rows:
    """Collects rows, merging duplicates (same type and value): highest score wins, earliest first_seen kept."""

    def __init__(self):
        self.by_key: dict[tuple, dict] = {}
        self.merged = 0
        self.skipped: dict[str, int] = {}

    def skip(self, reason: str) -> None:
        self.skipped[reason] = self.skipped.get(reason, 0) + 1

    def add(self, kind: str, value: str, category: str, confidence: int, score: int, first_seen: str = "",
            description: str = "") -> None:
        key = (kind, value)
        row = {"indicator": value, "type": kind, "category": category, "confidence": str(confidence),
               "score": str(score), "first_seen": first_seen, "description": description[:1000]}
        old = self.by_key.get(key)
        if old is None:
            self.by_key[key] = row
            return
        self.merged += 1
        if int(row["score"]) > int(old["score"]):
            old.update(score=row["score"], category=row["category"], confidence=row["confidence"])
        if row["first_seen"] and (not old["first_seen"] or row["first_seen"] < old["first_seen"]):
            old["first_seen"] = row["first_seen"]
        if description and description not in old["description"]:
            old["description"] = (old["description"] + "; " + description)[:1000].lstrip("; ")


def _lines(text: str):
    for n, line in enumerate(text.splitlines(), start=1):
        yield n, line.strip()


def _plain(text: str, rows: _Rows, category: str, confidence: int, score: int, what: str) -> int:
    count = 0
    for _, line in _lines(text):
        count += 1
        if not line or line[0] in "#;":
            rows.skip("comment or blank")
            continue
        head = line.split("#", 1)[0].split(";", 1)[0].split()
        c = classify(head[0]) if head else None
        if c is None:
            rows.skip("not an IP, network or domain")
            continue
        rows.add(*c, category, confidence, score, "", what)
    return count


def _feodo(text: str, rows: _Rows) -> int:
    data = [ln for _, ln in _lines(text)]
    body = [ln for ln in data if ln and not ln.startswith("#")]
    rows.skipped["comment or blank"] = len(data) - len(body)
    for r in csv.reader(body, skipinitialspace=True):
        if len(r) < 6 or r[0] == "first_seen_utc":
            rows.skip("header or short row")
            continue
        c = classify(r[1])
        if c is None or c[0] != "ip":
            rows.skip("dst_ip is not an IP address")
            continue
        online = r[3].strip().lower() == "online"
        rows.add(c[0], c[1], "botnet_cc", 90, 90 if online else 75, _ts(r[0]),
                 f"Feodo {r[5].strip()} C2 port {r[2].strip()} ({r[3].strip()}, last online {r[4].strip() or '?'})")
    return len(data)


THREATFOX_TYPES = {"botnet_cc": ("botnet_cc", 85), "payload_delivery": ("malware", 70)}


def _threatfox(text: str, rows: _Rows) -> int:
    data = [ln for _, ln in _lines(text)]
    body = [ln for ln in data if ln and not ln.startswith("#")]
    rows.skipped["comment or blank"] = len(data) - len(body)
    for r in csv.reader(body, skipinitialspace=True):
        if len(r) < 10 or r[0] == "first_seen_utc":
            rows.skip("header or short row")
            continue
        value, ioc_type, threat = r[2].strip(), r[3].strip().lower(), r[4].strip().lower()
        category, score = THREATFOX_TYPES.get(threat, ("malicious", 60))
        conf = int(r[9]) if r[9].strip().isdigit() and 0 <= int(r[9]) <= 100 else 50
        desc = f"ThreatFox {r[7].strip() or r[5].strip()} ({threat}) ioc {r[1].strip()}"
        if ioc_type == "ip:port":
            host = value.rsplit(":", 1)[0].strip("[]")
            c = classify(host)
            if c is None or c[0] != "ip":
                rows.skip("ip:port without a valid IP")
                continue
        elif ioc_type == "domain":
            c = classify(value)
            if c is None or c[0] != "domain":
                rows.skip("invalid domain")
                continue
        elif ioc_type == "url":
            if not value.lower().startswith(("http://", "https://")) or len(value) > 2000 or any(ch.isspace() for ch in value):
                rows.skip("invalid url")
                continue
            c = ("url", value)
        else:
            rows.skip(f"ioc_type {ioc_type or '?'} (not matchable)")
            continue
        rows.add(c[0], c[1], category, conf, score, _ts(r[0]), desc)
    return len(data)


def _spamhaus(text: str, rows: _Rows) -> int:
    count = 0
    for _, line in _lines(text):
        count += 1
        if not line or line.startswith(";"):
            rows.skip("comment or blank")
            continue
        if line.startswith("{"):
            try:
                obj = json.loads(line)
            except ValueError:
                rows.skip("invalid JSON line")
                continue
            if "cidr" not in obj:
                rows.skip("JSON line without cidr (metadata)")
                continue
            value, ref = str(obj["cidr"]), str(obj.get("sblid", ""))
        else:
            parts = [x.strip() for x in line.split(";", 1)]
            value, ref = parts[0], parts[1] if len(parts) > 1 else ""
        c = classify(value)
        if c is None or c[0] not in ("ip", "cidr"):
            rows.skip("not an IP network")
            continue
        rows.add(c[0], c[1], "malicious", 90, 80, "", f"Spamhaus DROP {ref}".strip())
    return count


def convert(raw: bytes, fmt: str, *, category: str | None = None, score: int | None = None,
            confidence: int | None = None, label: str | None = None) -> Converted:
    if fmt not in FORMATS:
        raise FeedError(f"unknown format {fmt!r}; supported: {', '.join(FORMATS)}")
    if fmt == "ip_list" and category not in TI_CATEGORIES:
        raise FeedError(f"format ip_list needs --category, one of {list(TI_CATEGORIES)}")
    if fmt != "ip_list" and (category or score is not None or confidence is not None):
        raise FeedError("--category/--score/--confidence apply only to format ip_list (the others map them per row)")
    for name, v in (("score", score), ("confidence", confidence)):
        if v is not None and not 0 <= v <= 100:
            raise FeedError(f"{name} must be 0-100")
    text = _text(raw)
    rows = _Rows()
    if fmt == "tor_exit_list":
        n = _plain(text, rows, "tor_exit", 95, 60, "Tor exit relay")
    elif fmt == "ip_list":
        n = _plain(text, rows, category, 70 if confidence is None else confidence, 50 if score is None else score,
                   label or f"{category} list")
    elif fmt == "feodo_csv":
        n = _feodo(text, rows)
    elif fmt == "threatfox_csv":
        n = _threatfox(text, rows)
    else:
        n = _spamhaus(text, rows)
    if not rows.by_key:
        raise FeedError(f"no indicators found in the file for format {fmt} (skipped: {rows.skipped})")
    return Converted(fmt, hashlib.sha256(raw).hexdigest(), len(raw), n, list(rows.by_key.values()),
                     {k: v for k, v in rows.skipped.items() if v}, rows.merged)
