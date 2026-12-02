"""D2-10 – explainable, rule-based communication anomaly indicators.

Each rule is deterministic, uses configurable thresholds (see
``AnomalyThresholds`` in app/config.py, overridable per request) and returns
the record ids that triggered it. Indicators are prompts for analyst review –
they are not findings of wrongdoing, SIM cloning or fraud. A rule that cannot
be evaluated reports "insufficient data" instead of a result.

Numbers are canonical ``np-msisdn.v1`` values (IB-3). A party without a canonical value is
never treated as an identity: it is not a rule subject, never paired, never grouped with
other non-canonical parties, and is reported by the data-quality check
``missing_canonical_number`` instead. Local dates/hours use the display timezone
(Asia/Kathmandu) applied to the stored UTC instants.
"""

from __future__ import annotations

import hashlib
import re
from collections import defaultdict
from dataclasses import asdict
from datetime import date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

import psycopg

from app.cdr.core.analytics_config import AnomalyThresholds
from app.cdr.repositories import cdr_repository as repo
from app.cdr.repositories.cdr_repository import CdrFilters

DISCLAIMER = (
    "These indicators are rule-based observations that warrant analyst review. They do not establish "
    "identity, intent, SIM cloning, fraud or any wrongdoing, and must be corroborated with other evidence."
)
IMEI_FORMAT = re.compile(r"^\d{14,16}$")
MAX_PER_RULE = 50


def _fid(*parts: Any) -> str:
    return hashlib.sha1("|".join(str(p) for p in parts).encode()).hexdigest()[:12]


def _quality(n: int, extra: str = "") -> tuple[str, str]:
    conf = "high" if n >= 20 else "medium" if n >= 5 else "low"
    return conf, f"Based on {n} supporting record(s) with exact timestamps from the source CDR.{extra}"


class _Ctx:
    def __init__(self, rows: list[dict], tz: ZoneInfo, t: AnomalyThresholds, focus: str | None,
                 day_start: int, night_start: int, case_id: str):
        self.rows, self.tz, self.t, self.focus = rows, tz, t, focus
        self.day_start, self.night_start, self.case_id = day_start, night_start, case_id
        self.device_rows: list[dict] = rows
        self.findings: list[dict] = []
        self.insufficient: list[dict] = []
        self.rules: list[dict] = []
        self.by_number: dict[str, list[dict]] = defaultdict(list)
        for r in rows:
            r["_local"] = r["event_timestamp"].astimezone(tz)
            for n in {r["a_party_canonical"], r["b_party_canonical"]} - {None}:
                if focus is None or n == focus:
                    self.by_number[n].append(r)

    def add(self, rule: str, severity: str, title: str, description: str, reason: str,
            entity: dict, recs: list[dict], method: str, thresholds: dict, extra_quality: str = "") -> None:
        ids = [r["record_id"] for r in recs]
        conf, quality = _quality(len(ids), extra_quality)
        self.findings.append({
            "finding_id": _fid(rule, entity, ids[:1], ids[-1:]), "anomaly_type": rule, "severity": severity,
            "title": title, "description": description, "detection_reason": reason, "entity": entity,
            "observation_start": min((r["event_timestamp"] for r in recs), default=None),
            "observation_end": max((r["event_timestamp"] for r in recs), default=None),
            "supporting_record_ids": ids[:1000], "supporting_record_count": len(ids),
            "detection_method": method, "thresholds": thresholds, "confidence": conf,
            "evidence_quality": quality,
        })

    def skip(self, rule: str, reason: str) -> None:
        self.insufficient.append({"rule": rule, "reason": reason})


def _sev(value: float, threshold: float) -> str:
    return "high" if value >= 4 * threshold else "medium" if value >= 2 * threshold else "low"


# --------------------------------------------------------------------- rules
def rule_bursts(c: _Ctx) -> int:
    t, n_found = c.t, 0
    window = timedelta(minutes=t.burst_window_minutes)
    th = {"min_records": t.burst_min_records, "window_minutes": t.burst_window_minutes}
    if not any(len(v) >= t.burst_min_records for v in c.by_number.values()):
        c.skip("call_burst", f"No number has at least {t.burst_min_records} records in the selected scope.")
        return 0
    for number, recs in c.by_number.items():
        bursts: list[list[dict]] = []
        j = 0
        for i in range(len(recs)):
            while recs[i]["event_timestamp"] - recs[j]["event_timestamp"] > window:
                j += 1
            if i - j + 1 >= t.burst_min_records:
                seg = recs[j:i + 1]
                if bursts and bursts[-1][-1]["event_timestamp"] >= seg[0]["event_timestamp"]:
                    merged = {r["record_id"]: r for r in bursts[-1] + seg}
                    bursts[-1] = sorted(merged.values(), key=lambda r: (r["event_timestamp"], r["record_id"]))
                else:
                    bursts.append(seg)
        for b in bursts[:MAX_PER_RULE]:
            span = (b[-1]["event_timestamp"] - b[0]["event_timestamp"]).total_seconds() / 60
            c.add("call_burst", _sev(len(b), t.burst_min_records),
                  f"Burst of {len(b)} records for {number}",
                  f"{len(b)} communication records involving {number} within {span:.0f} minute(s).",
                  f"At least {t.burst_min_records} records occurred within a sliding {t.burst_window_minutes}-minute window.",
                  {"type": "number", "value": number}, b, "rule:sliding_time_window_count", th)
            n_found += 1
    return n_found


def rule_high_frequency_pairs(c: _Ctx) -> int:
    t, groups = c.t, defaultdict(list)
    for r in c.rows:
        a, b = r["a_party_canonical"], r["b_party_canonical"]
        if a is None or b is None or a == b:
            continue
        pair = tuple(sorted((a, b)))
        groups[(pair, r["_local"].date())].append(r)
    found = 0
    for (pair, day), recs in sorted(groups.items(), key=lambda kv: -len(kv[1])):
        if len(recs) < t.high_freq_pair_daily or found >= MAX_PER_RULE:
            continue
        c.add("high_frequency_communication", _sev(len(recs), t.high_freq_pair_daily),
              f"{len(recs)} records between {pair[0]} and {pair[1]} on {day}",
              f"{pair[0]} and {pair[1]} had {len(recs)} communication records on {day} (local date).",
              f"Daily count between one pair reached the threshold of {t.high_freq_pair_daily}.",
              {"type": "number_pair", "value": f"{pair[0]} ↔ {pair[1]}"}, recs, "rule:daily_pair_count",
              {"daily_pair_threshold": t.high_freq_pair_daily})
        found += 1
    return found


def rule_bulk_sms(c: _Ctx) -> int:
    t = c.t
    sms = [r for r in c.rows if r["comm_category"] == "SMS"]
    if not sms:
        c.skip("bulk_sms", "No SMS records in the selected scope.")
        return 0
    directed = [r for r in sms if r["direction"] != "UNKNOWN"]
    if not directed:
        c.skip("bulk_sms", f"{len(sms)} SMS record(s) found but the source call_type gives no direction, "
                           "so outgoing SMS volume cannot be determined.")
        return 0
    groups = defaultdict(list)
    for r in directed:
        if r["originator"] is None or r["recipient"] is None:
            continue  # no canonical sender/recipient: no identity to attribute the SMS to
        if c.focus is None or r["originator"] == c.focus:
            groups[(r["originator"], r["_local"].date())].append(r)
    found = 0
    for (sender, day), recs in groups.items():
        recipients = {r["recipient"] for r in recs}
        if len(recs) >= t.bulk_sms_min_messages and len(recipients) >= t.bulk_sms_min_recipients:
            c.add("bulk_sms", _sev(len(recs), t.bulk_sms_min_messages),
                  f"{len(recs)} outgoing SMS from {sender} on {day}",
                  f"{sender} sent {len(recs)} SMS to {len(recipients)} distinct recipients on {day}.",
                  f"At least {t.bulk_sms_min_messages} outgoing SMS to at least {t.bulk_sms_min_recipients} recipients in one day.",
                  {"type": "number", "value": sender}, recs, "rule:daily_outgoing_sms_fanout",
                  {"min_messages": t.bulk_sms_min_messages, "min_recipients": t.bulk_sms_min_recipients})
            found += 1
    return found


def rule_frequency_change(c: _Ctx) -> int:
    t, found, evaluated = c.t, 0, 0
    th = {"ratio": t.change_ratio, "min_count": t.change_min_count,
          "min_baseline_days": t.change_min_baseline_days, "baseline": "trailing 7 calendar days"}
    for number, recs in c.by_number.items():
        if len(recs) < t.change_min_count:
            continue
        per_day: dict[date, list[dict]] = defaultdict(list)
        for r in recs:
            per_day[r["_local"].date()].append(r)
        first = min(per_day)
        days = sorted(per_day)
        if (days[-1] - first).days < t.change_min_baseline_days:
            continue
        evaluated += 1
        for d in days:
            history_days = (d - first).days
            if history_days < t.change_min_baseline_days:
                continue
            window = [d - timedelta(days=k) for k in range(1, min(7, history_days) + 1)]
            mean = sum(len(per_day.get(x, [])) for x in window) / len(window)
            cnt = len(per_day[d])
            if cnt >= t.change_min_count and cnt >= t.change_ratio * max(mean, 1e-9):
                base = f"{mean:.1f}/day" if mean else "no activity"
                c.add("abrupt_frequency_change", _sev(cnt / max(mean, 1), t.change_ratio),
                      f"Activity spike for {number} on {d}",
                      f"{number} had {cnt} records on {d} versus a trailing average of {base}.",
                      f"Daily count ≥ {t.change_ratio}× the trailing average and ≥ {t.change_min_count} records.",
                      {"type": "number", "value": number}, per_day[d], "rule:daily_count_vs_trailing_mean", th)
                found += 1
    if evaluated == 0:
        c.skip("abrupt_frequency_change",
               f"No number has ≥ {t.change_min_count} records spanning more than "
               f"{t.change_min_baseline_days} days, so no baseline can be established.")
    return found


def rule_hour_shift(c: _Ctx) -> int:
    t, found, evaluated = c.t, 0, 0
    is_night = lambda r: not (c.day_start <= r["_local"].hour < c.night_start)  # noqa: E731
    for number, recs in c.by_number.items():
        if len(recs) < 2 * t.hour_shift_min_records:
            continue
        evaluated += 1
        half = len(recs) // 2
        early, late = recs[:half], recs[half:]
        e_share = sum(map(is_night, early)) / len(early)
        l_share = sum(map(is_night, late)) / len(late)
        if abs(l_share - e_share) >= t.hour_shift_night_delta:
            direction = "increased" if l_share > e_share else "decreased"
            c.add("calling_hour_change", "medium" if abs(l_share - e_share) >= 2 * t.hour_shift_night_delta else "low",
                  f"Night-time activity {direction} for {number}",
                  f"Night-time share {direction} from {e_share:.0%} (earlier {len(early)} records) "
                  f"to {l_share:.0%} (later {len(late)} records).",
                  f"Change in night share ≥ {t.hour_shift_night_delta:.0%} between the earlier and later halves of the number's records.",
                  {"type": "number", "value": number}, late, "rule:night_share_split_half",
                  {"night_share_delta": t.hour_shift_night_delta, "min_records_per_half": t.hour_shift_min_records,
                   "night_hours": f"{c.night_start:02d}:00–{c.day_start:02d}:00"})
            found += 1
    if evaluated == 0:
        c.skip("calling_hour_change",
               f"No number has ≥ {2 * t.hour_shift_min_records} records to compare earlier and later calling hours.")
    return found


def _device_maps(c: _Ctx):
    imei_nums: dict[str, dict[str, list[dict]]] = defaultdict(lambda: defaultdict(list))
    num_imeis: dict[str, dict[str, list[dict]]] = defaultdict(lambda: defaultdict(list))
    for r in c.device_rows:
        imei = (r["imei"] or "").strip()
        number = r["a_party_canonical"]
        if not imei or number is None:
            continue
        imei_nums[imei][number].append(r)
        num_imeis[number][imei].append(r)
    return imei_nums, num_imeis


def rule_devices(c: _Ctx) -> tuple[int, int]:
    t = c.t
    imei_nums, num_imeis = _device_maps(c)
    if not imei_nums:
        c.skip("imei_multiple_numbers", "No IMEI values in the selected records.")
        c.skip("number_multiple_imeis", "No IMEI values in the selected records.")
        return 0, 0
    a = b = 0
    caveat = " Shared or changed identifiers have many legitimate explanations (dual-SIM phones, device resale, repair)."
    for imei, nums in imei_nums.items():
        if len(nums) >= t.imei_multi_number_min:
            if c.focus and c.focus not in nums:
                continue
            recs = sorted((r for v in nums.values() for r in v), key=lambda r: r["event_timestamp"])
            detail = "; ".join(f"{n}: {len(v)} record(s)" for n, v in sorted(nums.items()))
            c.add("imei_multiple_numbers", "medium" if len(nums) >= 3 else "low",
                  f"IMEI {imei} recorded with {len(nums)} numbers",
                  f"IMEI {imei} appears on a-party records of {len(nums)} numbers ({detail}).",
                  f"Distinct numbers per IMEI ≥ {t.imei_multi_number_min}.",
                  {"type": "imei", "value": imei}, recs, "rule:distinct_numbers_per_imei",
                  {"min_numbers": t.imei_multi_number_min}, caveat)
            a += 1
    for number, imeis in num_imeis.items():
        if len(imeis) >= t.number_multi_imei_min and (c.focus is None or number == c.focus):
            periods = sorted((min(r["event_timestamp"] for r in v), max(r["event_timestamp"] for r in v), i)
                             for i, v in imeis.items())
            overlap = any(periods[k + 1][0] <= periods[k][1] for k in range(len(periods) - 1))
            recs = sorted((r for v in imeis.values() for r in v), key=lambda r: r["event_timestamp"])
            c.add("number_multiple_imeis", "medium" if overlap or len(imeis) >= 3 else "low",
                  f"{number} recorded with {len(imeis)} IMEIs",
                  f"{number} was recorded with {len(imeis)} different IMEIs"
                  + (" with overlapping observation periods." if overlap else " in sequential periods."),
                  f"Distinct IMEIs per number ≥ {t.number_multi_imei_min}"
                  + ("; observation periods overlap." if overlap else "."),
                  {"type": "number", "value": number}, recs, "rule:distinct_imeis_per_number",
                  {"min_imeis": t.number_multi_imei_min}, caveat)
            b += 1
    return a, b


def rule_data_quality(c: _Ctx) -> int:
    checks: dict[str, tuple[str, list[dict]]] = {
        "call_missing_duration": ("Call records without a duration",
                                  [r for r in c.rows if r["comm_category"] == "CALL" and r["duration_seconds"] is None]),
        "missing_imei": ("Records without an IMEI", [r for r in c.rows if not (r["imei"] or "").strip()]),
        "invalid_imei_format": ("IMEI values not in the standard 14–16 digit format",
                                [r for r in c.rows if (r["imei"] or "").strip() and not IMEI_FORMAT.match(r["imei"].strip())]),
        "missing_imsi": ("Records without an IMSI", [r for r in c.rows if not (r["imsi"] or "").strip()]),
        "missing_cell_id": ("Records without a cell/tower id", [r for r in c.rows if not (r["tower_id"] or "").strip()]),
        "unrecognised_call_type": ("Records with a missing or unrecognised call type",
                                   [r for r in c.rows if r["comm_category"] == "UNKNOWN"]),
        "self_communication": ("Records where a-party equals b-party",
                               [r for r in c.rows if r["a_party_canonical"] is not None
                                and r["a_party_canonical"] == r["b_party_canonical"]]),
        "missing_canonical_number": (
            "Records with a party that has no canonical phone number",
            [r for r in c.rows if r["a_party_canonical"] is None or r["b_party_canonical"] is None]),
    }
    seen: dict[tuple, list[dict]] = defaultdict(list)
    for r in c.rows:
        # Canonical number when there is one, else the ORIGINAL value verbatim (a literal
        # comparison of recorded values, not an identity).
        parties = tuple(r[f"{s}_canonical"] or ("original", (r[s] or "").strip())
                        for s in ("a_party", "b_party"))
        seen[(*parties, r["event_timestamp"], r["call_type"])].append(r)
    checks["possible_duplicate_events"] = (
        "Records sharing parties, timestamp and call type",
        [r for v in seen.values() if len(v) > 1 for r in v],
    )
    total, found = len(c.rows), 0
    for key, (title, recs) in checks.items():
        if not recs:
            continue
        share = len(recs) / total
        c.add("data_quality", "medium" if share >= 0.2 else "low", f"{title} ({len(recs)})",
              f"{len(recs)} of {total} records ({share:.0%}): {title.lower()}.",
              f"Field-level validation check '{key}'.", {"type": "dataset", "value": c.case_id},
              recs, f"rule:field_validation:{key}", {"check": key},
              " Data-quality issues can affect the reliability of other indicators.")
        found += 1
    return found


def detect(
    conn: psycopg.Connection, f: CdrFilters, *, focus: str | None, tz: ZoneInfo,
    thresholds: AnomalyThresholds, day_start: int, night_start: int,
) -> dict[str, Any]:
    scoped = CdrFilters(**{**f.__dict__, "numbers_any": [focus] if focus else None})
    rows = repo.event_rows(conn, scoped)
    c = _Ctx(rows, tz, thresholds, focus, day_start, night_start, f.case_id)
    if focus:
        # Device rules need every case record carrying the focus number's IMEIs,
        # not only records in which the focus number appears.
        own_imeis = sorted({(r["imei"] or "").strip() for r in rows if r["a_party_canonical"] == focus} - {""})
        extra = repo.event_rows(conn, CdrFilters(**{**f.__dict__, "imeis_any": own_imeis})) if own_imeis else []
        merged = {r["record_id"]: r for r in rows + extra}
        c.device_rows = sorted(merged.values(), key=lambda r: (r["event_timestamp"], r["record_id"]))
    if not rows:
        c.skip("all_rules", "No records match the selected case, number and time range.")
    else:
        for name, fn in (("call_burst", rule_bursts), ("high_frequency_communication", rule_high_frequency_pairs),
                         ("bulk_sms", rule_bulk_sms), ("abrupt_frequency_change", rule_frequency_change),
                         ("calling_hour_change", rule_hour_shift)):
            c.rules.append({"rule": name, "findings": fn(c)})
        a, b = rule_devices(c)
        c.rules.append({"rule": "imei_multiple_numbers", "findings": a})
        c.rules.append({"rule": "number_multiple_imeis", "findings": b})
        c.rules.append({"rule": "data_quality", "findings": rule_data_quality(c)})
    skipped = {s["rule"] for s in c.insufficient}
    for r in c.rules:
        r["status"] = "insufficient_data" if r["rule"] in skipped else "evaluated"
    order = {"high": 0, "medium": 1, "low": 2}
    c.findings.sort(key=lambda x: (order[x["severity"]], x["anomaly_type"],
                                   x["observation_start"] or datetime.min.replace(tzinfo=tz)))
    return {
        "records_evaluated": len(rows), "findings": c.findings, "insufficient_data": c.insufficient,
        "rules_evaluated": c.rules, "thresholds": asdict(thresholds), "disclaimer": DISCLAIMER,
    }
