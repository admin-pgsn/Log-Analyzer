"""End-to-end smoke test of the three running CDR sidecars with credentials built the way the host builds them.

    python backend/cdr/runner/smoke.py [--cdr-file X.csv] [--towers-file Y.csv] [--case TEST-CASE-1]

Needs the same environment as the launchers (CDR_SECRET, CDR_D1_PORT, ...) and the three services running on
127.0.0.1 after provision.py. Exits 0 when every check passes. It writes demo rows into the case it uses (default
SMOKE-<random>) - run it against a scratch database only. Test files default to D:/CDR_Analysis/test-data.
"""
from __future__ import annotations

import argparse
import sys
import time
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import common  # noqa: E402

import httpx  # noqa: E402
import jwt  # noqa: E402

RESULTS: list[tuple[bool, str]] = []


def check(ok: bool, what: str, detail: str = "") -> None:
    RESULTS.append((ok, what))
    print(f"[{'PASS' if ok else 'FAIL'}] {what}" + (f"  -- {detail}" if detail and not ok else ""), flush=True)


def main() -> int:
    print("OBSOLETE: this script drives the import service (D1) as a separate service on CDR_D1_PORT with its own tokens.\n"
          "D1 runs inside the main backend now (app/cdr, mounted at /api/cdr/proxy/d1); its checks are\n"
          "tests/test_cdr_import_inprocess.py. This script is replaced when D2 and D3 are merged as well.", file=sys.stderr)
    return 2


def _old_main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--case", default="SMOKE-" + uuid.uuid4().hex[:6].upper())
    ap.add_argument("--cdr-file", default="D:/CDR_Analysis/test-data/IN-UI-001_sample_cdr.csv")
    ap.add_argument("--towers-file", default="D:/CDR_Analysis/test-data/IN-UI-001_sample_towers_v2.csv")
    ap.add_argument("--number", default="919810000001")
    args = ap.parse_args()
    case = args.case
    d1 = f"http://127.0.0.1:{common.int_env('CDR_D1_PORT')}"
    d2 = f"http://127.0.0.1:{common.int_env('CDR_D2_PORT')}"
    d3 = f"http://127.0.0.1:{common.int_env('CDR_D3_PORT')}"
    d3_tok = f"http://127.0.0.1:{common.int_env('CDR_D3_TOKEN_PORT')}/__it/token"
    http = httpx.Client(timeout=60)

    # ---- D1: JWT built like the host does
    now = int(time.time())
    token = jwt.encode({"sub": "tester", "case_ids": [case], "roles": [], "iss": common.JWT_ISSUER,
                        "aud": common.JWT_AUDIENCE, "iat": now, "exp": now + 3600},
                       common.derive("d1-jwt"), algorithm="HS256")
    h1 = {"Authorization": f"Bearer {token}"}
    r = http.get(d1 + "/auth/me", headers=h1)
    check(r.status_code == 200 and case in r.json().get("case_ids", []), "D1 /auth/me accepts the host-built JWT", r.text)
    r = http.get(d1 + "/auth/me", headers={"Authorization": "Bearer " + jwt.encode({"sub": "x", "case_ids": [case]}, "wrong-key-wrong-key-wrong-key-wrong", algorithm="HS256")})
    check(r.status_code == 401, "D1 rejects a JWT signed with another key", str(r.status_code))
    r = http.get(d1 + "/health/db")
    check(r.status_code == 200, "D1 /health/db", r.text)

    data = Path(args.cdr_file).read_bytes()
    r = http.post(d1 + "/imports", headers=h1, data={"case_id": case, "process": "false"},
                  files=[("files", (Path(args.cdr_file).name, data, "text/csv"))])
    check(r.status_code == 201, "D1 upload", r.text)
    import_id = r.json()["import_id"]
    tz = common.profile()["source_tz"]
    mapping = {"a_party": "Caller", "b_party": "Callee", "timestamp": "Start Time", "duration_seconds": "Duration (secs)",
               "tower_id": "Cell ID", "lac": "LAC", "imei": "IMEI", "imsi": "IMSI", "call_type": "Call Type"}
    r = http.post(f"{d1}/imports/{import_id}/process", headers=h1,
                  json={"field_mapping": mapping, "source_timezone": tz, "source_timezone_confirmed": True})
    body = r.json() if r.status_code == 200 else {}
    check(r.status_code == 200 and body.get("accepted_rows") == 8 and body.get("rejected_rows") == 0,
          f"D1 process: 8 accepted, 0 rejected ({tz}, rule {common.profile()['msisdn_rule']})", r.text[:300])
    file_id = (body.get("files") or [{}])[0].get("source_file_id")
    r = http.get(f"{d1}/imports/{import_id}/records", headers=h1)
    items = r.json().get("items", []) if r.status_code == 200 else []
    check(len(items) == 8 and all(i.get("a_party_canonical") for i in items), "D1 records carry canonical numbers", r.text[:200])
    r = http.get(f"{d1}/source-files/{file_id}/custody-events", headers=h1)
    check(r.status_code == 200, "D1 custody events readable", r.text[:200])
    r = http.post(f"{d1}/source-files/{file_id}/verify-integrity", headers=h1)
    check(r.status_code == 200, "D1 verify-integrity", r.text[:200])
    other_jwt = jwt.encode({"sub": "tester", "case_ids": ["OTHER-CASE"], "roles": [], "iss": common.JWT_ISSUER,
                            "aud": common.JWT_AUDIENCE, "iat": now, "exp": now + 3600}, common.derive("d1-jwt"), algorithm="HS256")
    r = http.get(f"{d1}/imports/{import_id}", headers={"Authorization": f"Bearer {other_jwt}"})
    check(r.status_code in (403, 404), "D1 refuses an import of a case that is not in the token", str(r.status_code))

    # ---- D2 via the contract view
    h2 = {"X-Analyst-Id": "tester"}
    r = http.get(d2 + "/health")
    check(r.status_code == 200, "D2 /health", r.text)
    r = http.get(d2 + "/api/cdr/search", headers=h2, params={"case_id": case})
    total = r.json().get("total") if r.status_code == 200 else None
    check(r.status_code == 200 and total == 8, "D2 search sees the 8 imported records through c01_view", r.text[:300])
    r = http.get(d2 + "/api/cdr/search", headers=h2, params={"case_id": case, "number": args.number})
    check(r.status_code == 200 and (r.json().get("total") or 0) >= 1, f"D2 search by number {args.number}", r.text[:300])
    r = http.get(d2 + "/api/cdr/analytics/frequency", headers=h2, params={"case_id": case, "number": args.number})
    check(r.status_code == 200, "D2 frequency analytics", r.text[:300])
    r = http.get(d2 + "/api/cdr/analytics/top-contacts", headers=h2, params={"case_id": case, "number": args.number})
    check(r.status_code == 200, "D2 top contacts (contacts analytics)", r.text[:300])
    r = http.put(d2 + "/api/cdr/labels", headers=h2, params={"case_id": case},
                 json={"number": args.number, "label": "suspect", "note": "smoke"})
    check(r.status_code in (200, 201), "D2 label written to the shared audit store", r.text[:300])
    r = http.get(d2 + "/api/cdr/audit-events", headers=h2, params={"case_id": case})
    check(r.status_code == 200 and (r.json().get("total") or len(r.json().get("items", []))) >= 1, "D2 audit events written + readable", r.text[:300])

    # ---- D3 dynamic tokens
    def tok(role: str, user: str = "tester", c: str = case, key: str | None = None):
        return http.post(d3_tok, headers={"x-it-internal": key or common.derive("internal")},
                         json={"user": user, "case": c, "role": role})

    check(tok("analyst", key="wrong").status_code == 403, "D3 token endpoint refuses a wrong internal key")
    check(tok("superuser").status_code == 400, "D3 token endpoint refuses an unknown role tag")
    t = {role: tok(role, user=("rel" if role == "releaser" else "imp" if role == "importer" else "tester")).json().get("token")
         for role in ("analyst", "importer", "releaser", "viewer")}
    check(all(t.values()), "D3 tokens issued for analyst/importer/releaser/viewer")
    H = {k: {"Authorization": f"Bearer {v}"} for k, v in t.items()}
    api = d3 + "/api/cdr"
    r = http.get(d3 + "/api/cdr/d3/health")
    check(r.status_code == 200, "D3 health", r.text)
    r = http.get(f"{api}/towers", headers=H["viewer"])
    check(r.status_code == 200, "D3 viewer may read towers", r.text[:200])

    tower_bytes = Path(args.towers_file).read_bytes()
    q = {"source_type": "manual", "effective_from": "2026-01-01T00:00:00+05:30", "filename": "towers_v2.csv", "operator_code": ""}
    q.pop("operator_code")
    r = http.post(f"{api}/towers/import", headers={**H["viewer"], "Content-Type": "text/csv"}, params=q, content=tower_bytes)
    check(r.status_code == 403, "D3 viewer cannot import towers", str(r.status_code))
    r = http.post(f"{api}/towers/import", headers={**H["importer"], "Content-Type": "text/csv"}, params=q, content=tower_bytes)
    ok = r.status_code in (200, 201, 202)
    batch = (r.json().get("data") or r.json()).get("batch_id") if ok else None
    check(ok and batch, "D3 importer uploads the tower list", r.text[:300])
    r = http.post(f"{api}/towers/imports/{batch}/release", headers=H["importer"], json={"note": "self release"})
    check(r.status_code == 403, "D3 importer cannot release (two-person rule / no review right)", str(r.status_code))
    r = http.post(f"{api}/towers/imports/{batch}/release", headers=H["releaser"], json={"note": "smoke release"})
    again = r.status_code == 409 and "batch_not_awaiting_release" in r.text  # re-run: same file = duplicate of a released batch
    check(r.status_code == 200 or again, "D3 releaser releases the tower list" + (" (already released by an earlier run)" if again else ""), r.text[:300])
    r = http.get(f"{api}/towers", headers=H["analyst"])
    n = len((r.json().get("data") or [])) if r.status_code == 200 else 0
    check(r.status_code == 200 and n >= 5, f"D3 tower list now has {n} versions", r.text[:200])

    period = {"time_from": "2026-05-01T00:00:00+05:30", "time_to": "2026-07-01T00:00:00+05:30"}
    r = http.post(f"{api}/cases/{case}/locations/map", headers=H["analyst"], json={**period, "entities": []})
    towers = (r.json().get("data") or {}).get("towers") if r.status_code == 200 else None
    check(r.status_code == 200 and bool(towers), f"D3 map places the imported records on towers ({len(towers or [])} towers)", r.text[:400])
    r = http.post(f"{api}/cases/{case}/locations/timeline", headers=H["viewer"],
                  json={**period, "entity": {"kind": "msisdn", "value": args.number}})
    check(r.status_code == 200, "D3 timeline read (viewer)", r.text[:400])
    r = http.post(f"{api}/cases/{case}/locations/movement", headers=H["analyst"],
                  json={**period, "entity": {"kind": "msisdn", "value": args.number}})
    check(r.status_code == 200, "D3 movement read", r.text[:300])
    r = http.get(f"{api}/cases/{case}/custody", headers=H["analyst"])
    check(r.status_code == 200, "D3 custody read via D1 custody view", r.text[:300])
    r = http.get(f"{api}/cases/{case}/audit", headers=H["analyst"])
    check(r.status_code == 200, "D3 audit read from the shared audit store", r.text[:300])
    r = http.post(f"{api}/cases/{case}/reports", headers=H["viewer"], json={})
    check(r.status_code == 403, "D3 viewer cannot create a report", str(r.status_code))
    r = http.post(f"{api}/cases/{case}/reports", headers=H["analyst"],
                  json={**period, "format": "pdf", "entities": [{"kind": "msisdn", "value": args.number}], "title": "smoke"})
    report_id = (r.json().get("data") or {}).get("report_id") or (r.json().get("data") or {}).get("file_id") if r.status_code == 201 else None
    check(r.status_code == 201 and report_id, "D3 analyst creates a PDF report (file store + key ring)", r.text[:400])
    r = http.get(f"{api}/cases/{case}/reports/{report_id}/content", headers=H["viewer"])
    check(r.status_code == 200 and r.content[:4] == b"%PDF", "D3 viewer reads the report back (integrity check passes)", f"{r.status_code} {r.text[:200]}")
    # isolation: a token for the case must never reach another case
    other_early = tok("analyst", c="OTHER-CASE").json()["token"]
    r = http.get(f"{api}/cases/{case}/reports/{report_id}/content", headers={"Authorization": f"Bearer {other_early}"})
    check(r.status_code in (403, 404), "D3 other-case token cannot read this case's report", str(r.status_code))
    r = http.get(f"{api}/cases/OTHER-CASE/reports/{report_id}/content", headers={"Authorization": f"Bearer {other_early}"})
    check(r.status_code in (403, 404), "D3 report id is not reachable through another case's path", str(r.status_code))
    # /evidence/{id} routes address D3-stored files (here the report); D3 resolves the STORED case of the file.
    r = http.post(f"{api}/evidence/{report_id}/verifications", headers=H["analyst"])
    check(r.status_code == 201, "D3 resource-based evidence verification works for the token's case", f"{r.status_code} {r.text[:200]}")
    r = http.get(f"{api}/evidence/{report_id}/verifications", headers=H["viewer"])
    check(r.status_code == 200, "D3 evidence verification history readable (viewer)", f"{r.status_code} {r.text[:200]}")
    for method in ("get", "post"):
        r = getattr(http, method)(f"{api}/evidence/{report_id}/verifications", headers={"Authorization": f"Bearer {other_early}"})
        check(r.status_code in (403, 404), f"D3 resource-based evidence route ({method.upper()}) refused for another case's token", str(r.status_code))
    r = http.post(f"{api}/cases/OTHER-CASE/locations/map", headers=H["analyst"], json={**period, "entities": []})
    check(r.status_code in (403, 404), "D3 token of one case is refused on another case", str(r.status_code))
    r = http.get(f"{api}/cases/OTHER-CASE/custody", headers=H["analyst"])
    check(r.status_code in (403, 404), "D3 custody of another case refused", str(r.status_code))
    other = tok("analyst", c="OTHER-CASE").json()["token"]
    r = http.get(f"{api}/cases/{case}/custody", headers={"Authorization": f"Bearer {other}"})
    check(r.status_code in (403, 404), "D3 other-case token cannot read this case", str(r.status_code))
    r = http.get(f"{api}/towers", headers={"Authorization": "Bearer nonsense"})
    check(r.status_code == 401, "D3 rejects an invalid token", str(r.status_code))

    failed = [w for ok, w in RESULTS if not ok]
    print(f"\n{len(RESULTS) - len(failed)}/{len(RESULTS)} checks passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
