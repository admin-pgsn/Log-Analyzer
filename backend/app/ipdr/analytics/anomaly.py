"""Volume / frequency anomaly detection (IPDR-09; ARCHITECTURE §6.4). Model ``sec12-v1``.

Part of the ``AnalyticsStore`` swap point (§14.4): this module is pure computation over enriched
flow rows (subject, time, destination, volumes, geo, TI categories); ``app.anomaly.service`` loads
the rows and stores the detections. Stage 3 computes the same features with ClickHouse aggregates.

**Subjects and days.** A flow belongs to a subject: MSISDN (from the flow record or the covering
AAA session), else IMSI, else the subscriber IP. Features are aggregated per subject and **local
day** (the operator's time zone). A day is scored when its local midnight falls inside the
requested range; the whole local day is used. Only days **completely covered** by the operator's
loaded data (first to last flow) are scored or used as history, so a day cut off by the start or end
of the data does not look like a drop or a night-time burst.

**Baselines (statistical detectors).** For a scored day, the history is the subject's previous days
within ``history_days`` (28), counted from the subject's first observed day, with days without
traffic counted as 0. No score is produced with fewer than ``min_history_days`` (7) history days
(minimum-history guard). Baseline = median and MAD of the history values.
``robust_z = (x − median) / (1.4826 · MAD′)``, where ``MAD′ = max(MAD, 5 % of median, feature floor)``
(so a perfectly flat history cannot make tiny changes look extreme).
``score = 100 · z / (z + 20)`` (z = 6 → 23, z = 100 → 83).

Detectors:

* ``volume_spike``: daily bytes (up + down) or flow count, z ≥ 6 **and** ≥ 10 × median;
* ``exfil_ratio``: daily bytes **up**, z ≥ 6, ≥ 10 × median, upload share ≥ 60 %, ≥ 100 MB;
* ``fan_out``: daily distinct destination IPs, z ≥ 6, ≥ 3 × median, ≥ 20 destinations;
* ``night_shift``: share of the day's flows in local 00:00–05:00, z ≥ 6, share ≥ 50 %, ≥ 10 night flows;
* ``new_country`` / ``new_asn``: a destination country / ASN reached with ≥ 3 flows on the day and
  never in the history (needs a GeoIP dataset; same history guard);
* ``beaconing``: per (subject, destination IP) in the range: ≥ 12 flows, median gap 30–3600 s,
  coefficient of variation of the gaps ≤ 0.10; window = first to last flow;
* ``tor_vpn_onset``: first day with Tor (TI ``tor_relay``/``tor_exit``) or VPN (TI ``vpn`` or the
  SEC-09 protocol/port heuristic) traffic after ≥ 3 observed days without it. These clean days count
  from the subject's first observed day, including a partially covered one: onset compares presence
  and absence, not volumes.

Every detection carries a plain-language explanation and evidence (``details``); explanations
contain no subscriber identifiers.
"""
from __future__ import annotations

import statistics
from collections import Counter, defaultdict
from dataclasses import asdict, dataclass, field
from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

MODEL_VERSION = "sec12-v1"
DETECTORS = ("volume_spike", "exfil_ratio", "fan_out", "new_country", "new_asn", "night_shift", "beaconing",
             "tor_vpn_onset")
UTC = timezone.utc
VPN_PORTS = (500, 1194, 4500, 51820)
TOR_CATEGORIES = {"tor_relay", "tor_exit"}


@dataclass(frozen=True)
class Params:
    history_days: int = 28
    min_history_days: int = 7
    z_threshold: float = 6.0
    ratio_threshold: float = 10.0
    exfil_min_up_share: float = 0.6
    exfil_min_bytes_up: int = 100_000_000
    fanout_ratio: float = 3.0
    fanout_min_destinations: int = 20
    night_start_hour: int = 0
    night_end_hour: int = 5
    night_min_flows: int = 10
    night_min_share: float = 0.5
    new_geo_min_flows: int = 3
    beacon_min_flows: int = 12
    beacon_max_cv: float = 0.10
    beacon_min_period_s: float = 30.0
    beacon_max_period_s: float = 3600.0
    onset_clean_days: int = 3
    mad_floor_fraction: float = 0.05

    def as_dict(self) -> dict:
        return asdict(self)


# Absolute MAD floors per feature (bytes, flows, destinations, share).
FLOORS = {"bytes_total": 1_000_000, "bytes_up": 1_000_000, "flows": 2, "distinct_destinations": 2, "night_share": 0.02}


@dataclass
class FlowRow:
    ts: datetime                    # session start, tz-aware
    operator_id: int
    tz: ZoneInfo
    subject_type: str               # msisdn | imsi | subscriber_ip
    subject_value: str
    dst_ip: str
    bytes_up: int
    bytes_down: int
    protocol: int
    dst_port: int | None
    country: str | None = None
    asn: int | None = None
    ti: frozenset = frozenset()


@dataclass
class Detection:
    detector: str
    subject_type: str
    subject_value: str
    operator_id: int | None
    window_start: datetime
    window_end: datetime
    feature: str
    observed: float
    score: float
    explanation: str
    baseline_median: float | None = None
    baseline_mad: float | None = None
    robust_z: float | None = None
    details: dict = field(default_factory=dict)

    @property
    def key(self) -> tuple:
        return self.detector, self.subject_type, self.subject_value, self.feature, self.window_start


@dataclass
class _Day:
    flows: int = 0
    up: int = 0
    down: int = 0
    night: int = 0
    dsts: set = field(default_factory=set)
    countries: Counter = field(default_factory=Counter)
    asns: Counter = field(default_factory=Counter)
    tor: int = 0
    vpn: int = 0
    up_by_dst: Counter = field(default_factory=Counter)


def is_vpn(r: FlowRow) -> bool:
    return "vpn" in r.ti or r.protocol in (47, 50) or (r.protocol == 17 and r.dst_port in VPN_PORTS)


def z_score(x: float, history: list[float], feature: str, p: Params) -> tuple[float, float, float]:
    med = statistics.median(history)
    mad = statistics.median(abs(v - med) for v in history)
    mad_eff = max(mad, p.mad_floor_fraction * med, FLOORS[feature])
    return med, mad, (x - med) / (1.4826 * mad_eff)


def z_to_score(z: float) -> float:
    return round(min(100.0, max(0.0, 100.0 * z / (z + 20.0))), 1) if z > 0 else 0.0


def _fmt_bytes(n: float) -> str:
    for unit, div in (("GB", 1e9), ("MB", 1e6), ("kB", 1e3)):
        if abs(n) >= div:
            return f"{n / div:.2f} {unit}"
    return f"{n:.0f} B"


def _day_bounds(d: date, tz: ZoneInfo) -> tuple[datetime, datetime]:
    start = datetime.combine(d, time(0), tz)
    return start.astimezone(UTC), datetime.combine(d + timedelta(days=1), time(0), tz).astimezone(UTC)


def detect(rows: list[FlowRow], time_from: datetime, time_to: datetime, p: Params = Params(),
           detectors: tuple[str, ...] = DETECTORS, geo_available: bool = True) -> list[Detection]:
    days: dict[tuple, dict[date, _Day]] = defaultdict(dict)
    meta: dict[tuple, tuple[int, ZoneInfo]] = {}
    series: dict[tuple, list[datetime]] = defaultdict(list)
    span: dict[int, list[datetime]] = {}            # operator → [first, last] flow time in the loaded data
    for r in rows:
        subj = (r.subject_type, r.subject_value)
        meta.setdefault(subj, (r.operator_id, r.tz))
        sp = span.setdefault(r.operator_id, [r.ts, r.ts])
        sp[0], sp[1] = min(sp[0], r.ts), max(sp[1], r.ts)
        local = r.ts.astimezone(r.tz)
        d = days[subj].setdefault(local.date(), _Day())
        d.flows += 1
        d.up += r.bytes_up
        d.down += r.bytes_down
        d.up_by_dst[r.dst_ip] += r.bytes_up
        d.dsts.add(r.dst_ip)
        if p.night_start_hour <= local.hour < p.night_end_hour:
            d.night += 1
        if r.country:
            d.countries[r.country] += 1
        if r.asn is not None:
            d.asns[r.asn] += 1
        if r.ti & TOR_CATEGORIES:
            d.tor += 1
        if is_vpn(r):
            d.vpn += 1
        if time_from <= r.ts < time_to:
            series[(subj, r.dst_ip)].append(r.ts)

    out: list[Detection] = []
    for subj, by_day in days.items():
        op_id, tz = meta[subj]
        op_first, op_last = span[op_id]
        # Only local days fully covered by the operator's data are scored or used as history; a day cut
        # off by the start or end of the data would look like a drop or a night-time burst.
        observed_first = first = min(by_day)
        while _day_bounds(first, tz)[0] < op_first:
            first += timedelta(days=1)
        for d in sorted(by_day):
            w0, w1 = _day_bounds(d, tz)
            if not time_from <= w0 < time_to or d < first or w1 > op_last:
                continue
            hist = [first + timedelta(days=i) for i in range((d - first).days)][-p.history_days:]
            # Onset compares presence/absence, not magnitudes: a partially covered first day is still an
            # observed day without Tor/VPN, so clean days count from the first observed day.
            out += _onset(subj, op_id, d, w0, w1, by_day, observed_first, p, detectors)
            if len(hist) < p.min_history_days:
                continue
            out += _statistical(subj, op_id, d, w0, w1, by_day, hist, p, detectors, geo_available)
    if "beaconing" in detectors:
        for (subj, dst), ts in series.items():
            det = _beacon(subj, meta[subj][0], dst, sorted(ts), p)
            if det:
                out.append(det)
    out.sort(key=lambda x: (x.window_start, x.detector, x.subject_type, x.subject_value, x.feature))
    return out


def _statistical(subj, op_id, d, w0, w1, by_day, hist, p: Params, detectors, geo_available) -> list[Detection]:
    cur = by_day[d]
    get = lambda day: by_day.get(day, _Day())
    res = []
    n_hist = len(hist)

    def stat(detector, feature, x, values, extra_ok, fmt, details=None):
        med, mad, z = z_score(x, values, feature, p)
        ratio = x / max(med, FLOORS[feature])
        if z >= p.z_threshold and extra_ok(ratio):
            res.append(Detection(
                detector, *subj, op_id, w0, w1, feature, float(x), z_to_score(z),
                f"{feature.replace('_', ' ')} on {d.isoformat()} (local) = {fmt(x)} vs median {fmt(med)} "
                f"(MAD {fmt(mad)}) over {n_hist} previous days: robust z {z:.1f}, {ratio:.1f}× the median",
                float(med), float(mad), round(z, 3), {"day": d.isoformat(), "history_days": n_hist,
                                                      "ratio_to_median": round(ratio, 2), **(details or {})}))

    total = cur.up + cur.down
    if "volume_spike" in detectors:
        stat("volume_spike", "bytes_total", total, [get(h).up + get(h).down for h in hist],
             lambda r: r >= p.ratio_threshold, _fmt_bytes)
        stat("volume_spike", "flows", cur.flows, [get(h).flows for h in hist],
             lambda r: r >= p.ratio_threshold, lambda v: f"{v:.0f} flows")
    if "exfil_ratio" in detectors and total > 0:
        share = cur.up / total
        top_dst, top_up = cur.up_by_dst.most_common(1)[0] if cur.up_by_dst else (None, 0)
        stat("exfil_ratio", "bytes_up", cur.up, [get(h).up for h in hist],
             lambda r: r >= p.ratio_threshold and share >= p.exfil_min_up_share and cur.up >= p.exfil_min_bytes_up,
             _fmt_bytes, {"upload_share": round(share, 3), "top_destination": top_dst, "top_destination_bytes_up": top_up})
    if "fan_out" in detectors:
        stat("fan_out", "distinct_destinations", len(cur.dsts), [len(get(h).dsts) for h in hist],
             lambda r: r >= p.fanout_ratio and len(cur.dsts) >= p.fanout_min_destinations,
             lambda v: f"{v:.0f} destinations")
    if "night_shift" in detectors and cur.flows:
        share = cur.night / cur.flows
        stat("night_shift", "night_share", share,
             [(get(h).night / get(h).flows) if get(h).flows else 0.0 for h in hist],
             lambda r: share >= p.night_min_share and cur.night >= p.night_min_flows, lambda v: f"{v:.0%}",
             {"night_flows": cur.night, "flows": cur.flows,
              "night_hours_local": f"{p.night_start_hour:02d}:00-{p.night_end_hour:02d}:00"})
    if geo_available:
        for detector, attr, label in (("new_country", "countries", "country"), ("new_asn", "asns", "AS")):
            if detector not in detectors:
                continue
            seen = set().union(*(getattr(get(h), attr).keys() for h in hist))
            for val, n in sorted(getattr(cur, attr).items(), key=lambda i: str(i[0])):
                if val in seen or n < p.new_geo_min_flows:
                    continue
                res.append(Detection(
                    detector, *subj, op_id, w0, w1, f"{label.lower() if label == 'country' else 'asn'}:{val}", float(n),
                    round(min(100.0, 20.0 + 5.0 * n), 1),
                    f"first contact with {label} {val} on {d.isoformat()} (local): {n} flows; not reached on any of "
                    f"the {n_hist} previous days", details={"day": d.isoformat(), "history_days": n_hist,
                                                          "value": str(val), "flows": n}))
    return res


def _onset(subj, op_id, d, w0, w1, by_day, first, p: Params, detectors) -> list[Detection]:
    if "tor_vpn_onset" not in detectors:
        return []
    res = []
    clean = (d - first).days
    for feature, attr, base in (("tor", "tor", 70.0), ("vpn", "vpn", 50.0)):
        n = getattr(by_day[d], attr)
        if not n or clean < p.onset_clean_days:
            continue
        if any(getattr(by_day[x], attr) for x in by_day if x < d):
            continue
        res.append(Detection(
            "tor_vpn_onset", *subj, op_id, w0, w1, feature, float(n), round(min(100.0, base + n), 1),
            f"first {feature.upper()} traffic on {d.isoformat()} (local): {n} flows, after {clean} observed days "
            f"without it" + (" (TI tor_relay/tor_exit matches)" if feature == "tor" else
                             " (TI vpn matches or ESP/GRE/UDP 500, 1194, 4500, 51820)"),
            details={"day": d.isoformat(), "clean_days": clean, "flows": n}))
    return res


def _beacon(subj, op_id, dst, ts: list[datetime], p: Params) -> Detection | None:
    if len(ts) < p.beacon_min_flows:
        return None
    gaps = [(b - a).total_seconds() for a, b in zip(ts, ts[1:])]
    med = statistics.median(gaps)
    if not p.beacon_min_period_s <= med <= p.beacon_max_period_s:
        return None
    mean = statistics.fmean(gaps)
    cv = statistics.pstdev(gaps) / mean if mean > 0 else float("inf")
    if cv > p.beacon_max_cv:
        return None
    score = round(max(1.0, min(100.0, 100.0 * (1 - cv / p.beacon_max_cv) * min(1.0, len(ts) / (4 * p.beacon_min_flows)))), 1)
    return Detection(
        "beaconing", *subj, op_id, ts[0], ts[-1] if ts[-1] > ts[0] else ts[0] + timedelta(seconds=1), f"dst:{dst}",
        float(len(ts)), score,
        f"{len(ts)} connections to {dst} at a regular interval: median {med:.0f} s, coefficient of variation "
        f"{cv:.3f} (≤ {p.beacon_max_cv}), from {ts[0].astimezone(UTC):%Y-%m-%d %H:%M} to {ts[-1].astimezone(UTC):%H:%M} UTC",
        details={"destination": dst, "flows": len(ts), "median_gap_s": round(med, 3), "mean_gap_s": round(mean, 3),
                 "cv": round(cv, 4), "min_gap_s": min(gaps), "max_gap_s": max(gaps)})
