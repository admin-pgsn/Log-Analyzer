"""CSV import (pre-existing endpoint, moved out of main.py – contract unchanged).

LEGACY / DEVELOPMENT-ONLY (S5-B). Ingestion is owned by Developer 1; this endpoint only loads
sample data into Developer 2's own ``cdr_records`` table and is to be retired. It is refused
(409) when ``CDR_SOURCE=c01_view`` so it can never write into a shared Developer 1 database.

This endpoint is kept so the sample data can be loaded. Each row is stored with its original values in
``source_row`` so normalisation (upper-cased call_type, timezone
interpretation) never hides the original evidence.
"""

import csv
import io
import json
from datetime import datetime

from fastapi import APIRouter, Depends, File, HTTPException, Request, UploadFile

from app.config import get_settings
from app.db import get_connection
from app.security.auth import Analyst, CaseAccessPolicy, get_case_access_policy, get_current_analyst
from app.services import audit_service

router = APIRouter(prefix="/api/cdr", tags=["Import"])

REQUIRED_COLUMNS = {
    "record_id", "case_id", "import_id", "a_party", "b_party", "timestamp", "duration_seconds",
    "call_type", "imei", "imsi", "tower_id", "lac", "operator", "network_type", "source_file",
}


def parse_timestamp(value):
    """ISO 8601 timestamp WITH an explicit offset. A naive timestamp is rejected (OPEN-06):
    it is never interpreted in a default zone. The original text is kept in source_row."""
    parsed = datetime.fromisoformat(value.strip())
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ValueError(
            "Timestamp has no UTC offset; naive timestamps are not accepted "
            "(import through Developer 1 with a confirmed source timezone)."
        )
    return parsed


def import_cdr_rows(rows, uploaded_filename):
    imported_count = 0
    duplicate_count = 0
    with get_connection() as conn:
        with conn.cursor() as cur:
            for row in rows:
                missing = [field for field in REQUIRED_COLUMNS if field not in row]
                if missing:
                    raise ValueError(f"Missing CSV columns: {missing}")
                case_id = row["case_id"].strip()
                import_id = row["import_id"].strip()
                record_id = row["record_id"].strip()
                if not case_id or not import_id or not record_id:
                    raise ValueError("case_id, import_id and record_id are required")
                a_party = row["a_party"].strip()
                b_party = row["b_party"].strip()
                if not a_party or not b_party:
                    raise ValueError(f"Missing party number in record {record_id}")
                event_timestamp = parse_timestamp(row["timestamp"])
                duration_text = row["duration_seconds"].strip()
                duration = int(duration_text) if duration_text else None
                if duration is not None and duration < 0:
                    raise ValueError(f"Invalid duration in record {record_id}")
                source_file = row["source_file"].strip() or uploaded_filename
                operator_name = row["operator"].strip()

                cur.execute(
                    "INSERT INTO cases (case_id) VALUES (%s) ON CONFLICT (case_id) DO NOTHING",
                    (case_id,),
                )
                cur.execute(
                    """
                    INSERT INTO cdr_imports (case_id, import_id, source_file, operator_name)
                    VALUES (%s, %s, %s, %s)
                    ON CONFLICT (case_id, import_id) DO NOTHING
                    """,
                    (case_id, import_id, source_file, operator_name),
                )
                cur.execute(
                    """
                    INSERT INTO cdr_records (
                        case_id, import_id, record_id, a_party, b_party, event_timestamp,
                        duration_seconds, call_type, imei, imsi, tower_id, lac,
                        operator_name, network_type, source_file, source_row
                    )
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s::jsonb)
                    ON CONFLICT (case_id, record_id) DO NOTHING
                    """,
                    (
                        case_id, import_id, record_id, a_party, b_party, event_timestamp, duration,
                        row["call_type"].strip().upper(), row["imei"].strip(), row["imsi"].strip(),
                        row["tower_id"].strip(), row["lac"].strip(), operator_name,
                        row["network_type"].strip(), source_file,
                        json.dumps({k: v for k, v in row.items() if k is not None}),
                    ),
                )
                if cur.rowcount == 1:
                    imported_count += 1
                else:
                    duplicate_count += 1
    return {
        "message": "CDR import completed",
        "imported_records": imported_count,
        "duplicate_records_skipped": duplicate_count,
    }


@router.post("/import", deprecated=True,
             summary="LEGACY / development-only CSV import (use Developer 1 intake)")
async def upload_cdr(
    request: Request,
    file: UploadFile = File(...),
    analyst: Analyst = Depends(get_current_analyst),
    policy: CaseAccessPolicy = Depends(get_case_access_policy),
):
    if get_settings().cdr_source != "legacy_table":
        raise HTTPException(
            status_code=409,
            detail="Legacy import is disabled when CDR_SOURCE=c01_view; import through Developer 1.",
        )
    if not file.filename.lower().endswith(".csv"):
        raise HTTPException(status_code=400, detail="Please upload a CSV file")
    try:
        content = await file.read()
        text_content = content.decode("utf-8-sig")
        reader = csv.DictReader(io.StringIO(text_content))
        if not reader.fieldnames:
            raise ValueError("CSV file is empty")
        missing = REQUIRED_COLUMNS - set(reader.fieldnames)
        if missing:
            raise ValueError(f"Missing CSV columns: {sorted(missing)}")
        rows = list(reader)
        if not rows:
            raise ValueError("CSV contains no records")
        case_ids = sorted({(r.get("case_id") or "").strip() for r in rows})
        denied = [c for c in case_ids if c and not policy.can_access(analyst, c)]
        if denied:
            raise HTTPException(status_code=403, detail="You are not authorised to import into this case.")
        result = import_cdr_rows(rows, file.filename)
    except HTTPException:
        raise
    except UnicodeDecodeError:
        raise HTTPException(status_code=400, detail="CSV must use UTF-8 encoding")
    except Exception as error:
        raise HTTPException(status_code=400, detail=f"Import failed: {str(error)}")

    with get_connection() as conn:
        for case_id in case_ids:
            audit_service.record(
                conn, analyst, case_id=case_id, action_type="cdr.import", resource=request.url.path,
                parameters={"file": file.filename}, result_count=result["imported_records"],
            )
    return result
