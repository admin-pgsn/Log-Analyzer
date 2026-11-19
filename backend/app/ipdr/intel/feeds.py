"""Threat-intelligence feed snapshots (IPDR-05; ARCHITECTURE §6.3).

Feed file format (docs/DATA_FORMATS.md §6), UTF-8 CSV with header
``indicator,type,category,confidence,score,first_seen,description``:

* ``type``: ``ip`` (host address), ``cidr``, ``domain`` or ``url``; a domain written ``*.example.com`` also matches
  every subdomain (SEC-23, ``match_subdomains``), a plain domain only itself;
* ``category``: one of ``ti_indicator.category`` (malware, phishing, botnet_cc, darkweb_gateway, tor_exit,
  tor_relay, vpn, proxy, hosting, malicious; SEC-D1 vocabulary);
* ``confidence``, ``score``: integers 0-100; ``first_seen``: ISO-8601 with offset, or empty.

Versioning rules:

* Every load is a **snapshot** with the file's SHA-256, the retrieval time and a version label.
  Loading the same file again for the same feed is a no-op (``already_loaded``).
* A new snapshot **closes** the previous snapshot's open indicators of that feed
  (``valid_to = retrieved_at``) and its own indicators become the active set
  (``valid_from = first_seen``, or the retrieval time when the feed gives none). Older matches keep
  pointing at the indicator version that produced them, so a report can say "known bad at the time"
  versus "known bad now".
* A snapshot must be newer than the feed's current one (no out-of-order history).
* Validation is strict: by default any invalid row rejects the whole file, so a feed is never
  silently half-loaded. ``allow_partial`` loads the valid rows and records the rejected ones in the
  audit entry.
* Analyst watchlists (feeds ``wl_*``, SEC-23) were removed on 2026-11-11 (owner, E16).
"""
from __future__ import annotations

import csv
import hashlib
import io
import ipaddress
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from sqlalchemy import Engine, text

from app.ipdr.intel.matching import match_snapshot
from app.ipdr.models.intel import TI_CATEGORIES
from app.ipdr.security import audit
from app.ipdr.security.audit import SYSTEM, Actor

UTC = timezone.utc
COLUMNS = ["indicator", "type", "category", "confidence", "score", "first_seen", "description"]
FEED_RE = re.compile(r"^[a-z0-9_]{2,64}$")
DOMAIN_RE = re.compile(r"^[a-z0-9_-]+(\.[a-z0-9_-]+)+$")
MAX_BYTES = 50_000_000


class FeedError(ValueError):
    pass


@dataclass
class Indicator:
    line: int
    indicator_type: str
    ip_network: str | None
    domain: str | None
    url: str | None
    category: str
    confidence: int
    score: int
    first_seen: datetime | None
    description: str | None
    match_subdomains: bool = False

    @property
    def key(self) -> tuple:
        return self.indicator_type, self.ip_network or self.domain or self.url, self.match_subdomains

    @property
    def value(self) -> str:
        if self.domain:
            return ("*." if self.match_subdomains else "") + self.domain
        if self.indicator_type == "ip":
            return (self.ip_network or "").split("/")[0]
        return self.ip_network or self.url or ""


@dataclass
class LoadResult:
    snapshot_id: int
    feed: str
    version_label: str
    sha256: str
    indicators: int
    rejected: list[dict] = field(default_factory=list)
    closed_previous: int = 0
    retro_matches: dict[str, int] = field(default_factory=dict)
    already_loaded: bool = False


def _int(value: str, name: str) -> int:
    if not value.strip().isdigit() or not 0 <= int(value) <= 100:
        raise ValueError(f"{name} must be an integer 0-100")
    return int(value)


def _row(n: int, r: dict[str, str], retrieved_at: datetime) -> Indicator:
    kind, value = r["type"].strip().lower(), r["indicator"].strip()
    ip_network = domain = url = None
    subdomains = False
    if kind == "ip":
        try:
            ip_network = str(ipaddress.ip_network(str(ipaddress.ip_address(value))))
        except ValueError:
            raise ValueError(f"not an IP address: {value!r}") from None
    elif kind == "cidr":
        try:
            ip_network = str(ipaddress.ip_network(value, strict=True))
        except ValueError:
            raise ValueError(f"not a CIDR network (host bits must be zero): {value!r}") from None
    elif kind == "domain":
        domain = value.lower().rstrip(".")
        if domain.startswith("*."):
            domain, subdomains = domain[2:], True
        if len(domain) > 253 or not DOMAIN_RE.fullmatch(domain):
            raise ValueError(f"not a domain name: {value!r}")
    elif kind == "url":
        if not re.match(r"^https?://\S+$", value, re.I) or len(value) > 2000:
            raise ValueError(f"not an http(s) URL: {value!r}")
        url = value
    else:
        raise ValueError(f"unknown type {r['type']!r} (ip, cidr, domain, url)")
    category = r["category"].strip().lower()
    if category not in TI_CATEGORIES:
        raise ValueError(f"unknown category {r['category']!r}; allowed {list(TI_CATEGORIES)}")
    first_seen = None
    if r["first_seen"].strip():
        try:
            first_seen = datetime.fromisoformat(r["first_seen"].strip().replace("Z", "+00:00"))
        except ValueError:
            raise ValueError(f"first_seen is not ISO-8601: {r['first_seen']!r}") from None
        if first_seen.tzinfo is None:
            raise ValueError("first_seen must include a UTC offset")
        if first_seen > retrieved_at:
            raise ValueError("first_seen is after the feed's retrieval time")
    description = (r.get("description") or "").strip()[:1000] or None
    return Indicator(n, kind, ip_network, domain, url, category, _int(r["confidence"], "confidence"),
                     _int(r["score"], "score"), first_seen, description, subdomains)


def parse_feed(data: bytes, retrieved_at: datetime) -> tuple[list[Indicator], list[dict]]:
    """Validate a feed file; returns (indicators, rejected rows as {line, reason})."""
    try:
        content = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise FeedError("feed must be UTF-8") from None
    reader = csv.DictReader(io.StringIO(content, newline=""))
    if not reader.fieldnames or [f.strip() for f in reader.fieldnames] != COLUMNS:
        raise FeedError(f"header must be: {','.join(COLUMNS)}")
    good: list[Indicator] = []
    bad: list[dict] = []
    seen: dict[tuple, int] = {}
    for n, r in enumerate(reader, start=2):
        if None in r or any(v is None for v in r.values()):
            bad.append({"line": n, "reason": "field count differs from header"})
            continue
        try:
            ind = _row(n, r, retrieved_at)
        except ValueError as exc:
            bad.append({"line": n, "reason": str(exc)[:200]})
            continue
        if ind.key in seen:
            bad.append({"line": n, "reason": f"duplicate of line {seen[ind.key]}"})
            continue
        seen[ind.key] = n
        good.append(ind)
    return good, bad


def load_feed(engine: Engine, path: Path, *, feed: str, retrieved_at: datetime | None = None,
              version_label: str | None = None, source_url: str | None = None, allow_partial: bool = False,
              retro: bool = True, actor: Actor = SYSTEM) -> LoadResult:
    data = Path(path).read_bytes()
    if len(data) > MAX_BYTES:
        raise FeedError(f"feed file larger than {MAX_BYTES // 1_000_000} MB")
    return load_feed_data(engine, data, feed=feed, retrieved_at=retrieved_at, version_label=version_label,
                          source_url=source_url, allow_partial=allow_partial, retro=retro, actor=actor)


def load_feed_data(engine: Engine, data: bytes, *, feed: str, retrieved_at: datetime | None = None,
                   version_label: str | None = None, source_url: str | None = None, allow_partial: bool = False,
                   retro: bool = True, actor: Actor = SYSTEM, source_sha256: str | None = None,
                   source_info: dict | None = None) -> LoadResult:
    """Load feed content in the format above. ``source_sha256`` (SEC-24 importers) is the SHA-256 of the provider's
    original file, which ``data`` was converted from; the snapshot is identified by it, so loading the same download
    twice is a no-op, and ``source_info`` (format, original rows, skipped lines) goes into the audit entry."""
    if not FEED_RE.fullmatch(feed):
        raise FeedError("feed name must match ^[a-z0-9_]{2,64}$")
    digest = source_sha256 or hashlib.sha256(data).hexdigest()
    retrieved_at = (retrieved_at or datetime.now(UTC))
    if retrieved_at.tzinfo is None:
        raise FeedError("retrieved_at must include a UTC offset")
    retrieved_at = retrieved_at.astimezone(UTC)
    version_label = version_label or f"{retrieved_at:%Y%m%dT%H%M%SZ}-{digest[:8]}"

    with engine.begin() as conn:
        same = conn.execute(text("SELECT id, version_label, indicator_count FROM ti_feed_snapshot "
                                 "WHERE feed = :f AND sha256 = :s"), {"f": feed, "s": digest}).first()
        if same is not None:
            return LoadResult(same.id, feed, same.version_label, digest, same.indicator_count, already_loaded=True)
    indicators, rejected = parse_feed(data, retrieved_at)
    if rejected and not allow_partial:
        shown = "; ".join(f"line {r['line']}: {r['reason']}" for r in rejected[:20])
        raise FeedError(f"{len(rejected)} invalid row(s), nothing loaded: {shown}")
    if not indicators:
        raise FeedError("feed contains no valid indicators")

    with engine.begin() as conn:
        snap, closed, matches = store_snapshot(conn, feed=feed, version_label=version_label, source_url=source_url,
                                               digest=digest, retrieved_at=retrieved_at, indicators=indicators,
                                               retro=retro, loaded_by=actor.username)
        audit.append(conn, actor, "intel.feed_load", target_type="ti_feed_snapshot", target_ref=f"{feed}:{version_label}",
                     details={"feed": feed, "version_label": version_label, "sha256": digest,
                              "retrieved_at": retrieved_at.isoformat(), "source_url": source_url,
                              "indicators": len(indicators), "rejected": rejected[:100],
                              "rejected_count": len(rejected), "closed_previous": closed,
                              "retro_matches": matches, **({"source": source_info} if source_info else {})})
    return LoadResult(snap, feed, version_label, digest, len(indicators), rejected, closed, matches)


def store_snapshot(conn, *, feed: str, version_label: str, source_url: str | None, digest: str, retrieved_at: datetime,
                   indicators: list[Indicator], retro: bool, loaded_by: str | None) -> tuple[int, int, dict[str, int]]:
    """Insert a snapshot in the caller's transaction: close the feed's open indicators, add the new ones, and
    retro-hunt stored flows. Returns (snapshot id, indicators closed, retro matches)."""
    latest = conn.execute(text("SELECT max(retrieved_at) FROM ti_feed_snapshot WHERE feed = :f"), {"f": feed}).scalar()
    if latest is not None and retrieved_at <= latest:
        raise FeedError(f"retrieved_at {retrieved_at.isoformat()} is not newer than the feed's current snapshot "
                        f"({latest.astimezone(UTC).isoformat()})")
    if conn.execute(text("SELECT 1 FROM ti_feed_snapshot WHERE feed = :f AND version_label = :v"),
                    {"f": feed, "v": version_label}).first():
        raise FeedError(f"version label {version_label!r} already exists for feed {feed!r} (with different content)")
    snap = conn.execute(
        text("INSERT INTO ti_feed_snapshot (feed, version_label, source_url, sha256, retrieved_at, indicator_count, "
             "loaded_by) VALUES (:f, :v, :u, :s, :r, :n, :by) RETURNING id"),
        {"f": feed, "v": version_label, "u": source_url, "s": digest, "r": retrieved_at, "n": len(indicators),
         "by": (loaded_by or "")[:64] or None},
    ).scalar_one()
    closed = conn.execute(
        text("UPDATE ti_indicator i SET valid_to = :r FROM ti_feed_snapshot s "
             "WHERE s.id = i.snapshot_id AND s.feed = :f AND s.id <> :snap AND i.valid_to IS NULL"),
        {"r": retrieved_at, "f": feed, "snap": snap},
    ).rowcount
    if indicators:
        conn.execute(
            text("INSERT INTO ti_indicator (snapshot_id, indicator_type, ip_network, domain, url, category, confidence, "
                 "score, first_seen, valid_from, valid_to, description, match_subdomains) VALUES (:snap, :t, "
                 "CAST(:ip AS cidr), :d, :u, :c, :conf, :score, :fs, :vf, NULL, :desc, :sub)"),
            [{"snap": snap, "t": i.indicator_type, "ip": i.ip_network, "d": i.domain, "u": i.url, "c": i.category,
              "conf": i.confidence, "score": i.score, "fs": i.first_seen, "vf": i.first_seen or retrieved_at,
              "desc": i.description, "sub": i.match_subdomains} for i in indicators],
        )
    matches = match_snapshot(conn, snap) if retro and indicators else {}
    return snap, closed, matches
