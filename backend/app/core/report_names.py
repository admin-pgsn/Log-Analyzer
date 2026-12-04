"""One file-name pattern for every PDF Knight Hawk hands out: ``<case>-<kind>-<number>-v<version>.<ext>``.

``KH-2026-0007-RPT-0001-v1.pdf`` is a case-management report, ``KH-2026-0007-IPDR-0001-v1.pdf`` an IPDR export report,
``KH-2026-0007-CDR-0001-v1.pdf`` a CDR analysis report and ``KH-2026-0007-CDRL-0001-v1.pdf`` a CDR location report.
The case id leads, so a file can be filed and found by case; the number counts the reports of that kind in that case.
"""
import re


def report_file_name(case_ref: str, kind: str, number: int, *, version: int = 1, ext: str = "pdf") -> str:
    safe_case = re.sub(r"[^A-Za-z0-9._-]", "_", case_ref or "") or "case"
    return f"{safe_case}-{kind}-{number:04d}-v{version}.{ext}"
