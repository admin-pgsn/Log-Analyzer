"""Export endpoints (SEC-13, IPDR-11).

* ``POST /api/v1/exports``: create a package from a source query (``export.create``: supervisor) for an
  **open case**, with a justification (≥ 20 characters) and optional recipient. Masked unless the
  exporter holds an active unmask grant for the case. Audited (``export.create``) in the same
  transaction as the ``exports`` row.
* ``GET /api/v1/exports``: list (``export.create`` or ``audit.read``), optionally by case.
* ``GET /api/v1/exports/{id}``: record and manifest. ``GET /api/v1/exports/{id}/verify``: re-hash files
  and check the signature with the system's public key and the recorded manifest hash.
* ``GET /api/v1/exports/{id}/files/{name}``: download one package file (``export.create``; audited).
* ``POST /api/v1/exports/{id}/delete`` (E20, owner 2026-11-12): delete an export with a reason (``export.create``;
  audited ``export.delete``). The record stays as a tombstone, the package files are removed; deleted exports are left
  out of ``GET /exports`` unless ``include_deleted=true``; verify and download answer 410.
"""
from __future__ import annotations

import json
import uuid
from pathlib import Path
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
from sqlalchemy import text
from sqlalchemy.exc import OperationalError

from app.core.report_names import report_file_name
from app.ipdr.analytics.search import _iso, set_timeout
from app.ipdr.api.deps import client_ip, open_case, require, require_any
from app.ipdr.exports import service as X
from app.ipdr.exports import signing
from app.ipdr.exports.sources import ExportError
from app.ipdr.security import audit
from app.ipdr.security.accounts import Principal
from app.ipdr.security.masking import policy_for
from app.ipdr.security.permissions import AUDIT_READ, EXPORT_CREATE

router = APIRouter(prefix="/api/v1/exports", tags=["exports"])


class ExportRequest(BaseModel):
    case_ref: str = Field(min_length=3, max_length=128)
    source: Literal["flows", "aaa_sessions", "cdrs", "nat_resolution", "subscriber_timeline", "ti_matches", "anomalies",
                    "case_report"]                     # E18: formal case report (PDF / XLSX, chosen sections)
    params: dict
    format: Literal["csv", "xlsx", "pdf"]
    justification: str = Field(min_length=20, max_length=2000)
    recipient: str | None = Field(default=None, max_length=200)


_reader = require_any(EXPORT_CREATE, AUDIT_READ)


class DeleteBody(BaseModel):
    reason: str = Field(min_length=5, max_length=500)


@router.post("", status_code=201)
def create(body: ExportRequest, request: Request, p: Principal = Depends(require(EXPORT_CREATE))):
    s = request.app.state.settings
    with request.app.state.engine.begin() as conn:
        open_case(conn, body.case_ref, p)
        case_id = conn.execute(text("SELECT id FROM case_links WHERE case_ref = :c"), {"c": body.case_ref}).scalar_one()
        policy = policy_for(conn, p, body.case_ref, approval_required=s.UNMASK_REQUIRES_APPROVAL,
                            masking=s.MASKING_ENABLED)
        set_timeout(conn, s.EXPORT_TIMEOUT_S)
        try:
            r = X.create_export(conn, s, actor_username=p.actor.username, user_id=p.user_id, case_ref=body.case_ref,
                                case_id=case_id, source_type=body.source, params=body.params, fmt=body.format,
                                justification=body.justification, recipient=body.recipient, policy=policy)
        except ExportError as exc:
            raise HTTPException(422, str(exc)) from None
        except OperationalError as exc:
            if getattr(exc.orig, "sqlstate", None) == "57014":
                raise HTTPException(503, f"export exceeded {s.EXPORT_TIMEOUT_S} s; narrow the query") from None
            raise
        set_timeout(conn, 0)
        try:
            if r.key_created:
                audit.append(conn, p.actor, "export.keygen", target_type="signing_key",
                             target_ref=r.manifest["key_fingerprint"], client_ip=client_ip(request),
                             details={"algorithm": "Ed25519", "fingerprint": r.manifest["key_fingerprint"]})
            audit.append(conn, p.actor, "export.create", target_type="export", target_ref=r.export_id,
                         case_ref=body.case_ref, justification=body.justification, client_ip=client_ip(request),
                         details={"source": body.source, "format": body.format, "rows": r.row_count,
                                  "query_sha256": r.manifest["query_sha256"], "manifest_sha256": r.manifest_sha256,
                                  "key_fingerprint": r.manifest["key_fingerprint"], "masked": r.manifest["masked"],
                                  "grant_id": r.manifest["grant_id"], "recipient": body.recipient,
                                  "files": [f["name"] for f in r.manifest["files"]],
                                  "source_batches": len(r.manifest["source_batches"]),
                                  **({"sections": [x["id"] for x in r.manifest["report"]["sections"]]}
                                     if "report" in r.manifest else {})})
        except Exception:
            X.remove_package(r.directory)
            raise
    return {"export_id": r.export_id, "rows": r.row_count, "masked": r.manifest["masked"],
            "manifest_sha256": r.manifest_sha256, "key_fingerprint": r.manifest["key_fingerprint"],
            "files": [f["name"] for f in r.manifest["files"]] + ["manifest.json", "manifest.sig", "signing_key.pub.pem"]}


def _record(conn, export_id: str, p=None):
    try:
        eid = uuid.UUID(export_id)
    except ValueError:
        raise HTTPException(404, f"no export {export_id}") from None
    row = conn.execute(text("SELECT e.*, c.case_ref, u.username FROM exports e JOIN case_links c ON c.id = e.case_id "
                            "JOIN app_user u ON u.id = e.created_by WHERE e.id = :i"), {"i": eid}).first()
    if row is None or (p is not None and not p.may_open(row.case_ref)):
        raise HTTPException(404, f"no export {export_id}")
    return row


def _out(r) -> dict:
    return {"export_id": str(r.id), "case_ref": r.case_ref, "created_by": r.username, "created_at": _iso(r.created_at),
            "source": r.source_type, "format": r.format, "rows": r.row_count, "masked": r.masked,
            "grant_id": str(r.grant_id) if r.grant_id else None, "justification": r.justification,
            "recipient": r.recipient, "query_sha256": r.query_sha256, "manifest_sha256": r.manifest_sha256,
            "key_fingerprint": r.key_fingerprint, "files": r.files,
            "deleted_at": _iso(r.deleted_at), "deleted_by": r.deleted_by, "delete_reason": r.delete_reason}


def _alive(r, export_id: str):
    if r.deleted_at is not None:
        raise HTTPException(410, f"export {export_id} was deleted by {r.deleted_by} at {_iso(r.deleted_at)}")
    return r


@router.get("")
def list_exports(request: Request, case_ref: str | None = None, include_deleted: bool = False,
                 p: Principal = Depends(_reader)):
    with request.app.state.engine.connect() as conn:
        rows = conn.execute(text("SELECT e.*, c.case_ref, u.username FROM exports e JOIN case_links c ON c.id = e.case_id "
                                 "JOIN app_user u ON u.id = e.created_by WHERE (CAST(:c AS text) IS NULL OR c.case_ref = :c) "
                                 "AND (:d OR e.deleted_at IS NULL) "
                                 "ORDER BY e.created_at DESC"), {"c": case_ref, "d": include_deleted}).all()
    return [_out(r) for r in rows if p.may_open(r.case_ref)]


@router.get("/{export_id}")
def get_export(export_id: str, request: Request, p: Principal = Depends(_reader)):
    s = request.app.state.settings
    with request.app.state.engine.connect() as conn:
        r = _record(conn, export_id, p)
    if r.deleted_at is not None:                      # E20: tombstone, the package files are gone
        return {**_out(r), "manifest": None}
    manifest = json.loads((Path(s.EXPORT_DIR) / r.storage_path / "manifest.json").read_bytes())
    return {**_out(r), "manifest": manifest}


@router.get("/{export_id}/verify")
def verify_export(export_id: str, request: Request, p: Principal = Depends(_reader)):
    s = request.app.state.settings
    with request.app.state.engine.connect() as conn:
        r = _alive(_record(conn, export_id, p), export_id)
    pub = signing.public_path(s.EXPORT_SIGNING_KEY)
    result = X.verify_package(Path(s.EXPORT_DIR) / r.storage_path, pub.read_bytes() if pub.exists() else None)
    db_ok = result.get("manifest_sha256") == r.manifest_sha256 and result.get("key_fingerprint") == r.key_fingerprint
    if not db_ok:
        result["problems"].append("manifest does not match the export record in the database")
    return {**result, "database_record_matches": db_ok, "valid": result["valid"] and db_ok}


def _download_name(conn, r, name: str) -> str:
    """A PDF of the package is saved as ``<case>-IPDR-<n>-v1.pdf`` (n: this export's place among the case's exports); the
    other files keep their names, because the signed manifest lists the package files by name."""
    if not name.lower().endswith(".pdf"):
        return name
    number = conn.execute(text("SELECT count(*) FROM exports x WHERE x.case_id = :c AND (x.created_at, x.id) <= (:at, :id)"),
                          {"c": r.case_id, "at": r.created_at, "id": r.id}).scalar()
    return report_file_name(r.case_ref, "IPDR", int(number or 1))


@router.get("/{export_id}/files/{name}")
def download(export_id: str, name: str, request: Request, p: Principal = Depends(require(EXPORT_CREATE))):
    s = request.app.state.settings
    with request.app.state.engine.begin() as conn:
        r = _alive(_record(conn, export_id, p), export_id)
        if name not in {f["name"] for f in r.files}:
            raise HTTPException(404, f"no file {name!r} in export {export_id}")
        audit.append(conn, p.actor, "export.download", target_type="export", target_ref=str(r.id), case_ref=r.case_ref,
                     client_ip=client_ip(request), details={"file": name})
        saved_as = _download_name(conn, r, name)
    return FileResponse(Path(s.EXPORT_DIR) / r.storage_path / name, filename=saved_as)


@router.post("/{export_id}/delete")
def delete_export(export_id: str, body: DeleteBody, request: Request, p: Principal = Depends(require(EXPORT_CREATE))):
    """E20 (owner 2026-11-12): delete an export with a reason; tombstone kept, package files removed, audited."""
    s = request.app.state.settings
    with request.app.state.engine.begin() as conn:
        r = _record(conn, export_id, p)
        try:
            out = X.delete_export(conn, s, r.id, reason=body.reason, actor=p.actor, client_ip=client_ip(request))
        except ExportError as exc:
            raise HTTPException(409 if "already deleted" in str(exc) else 422, str(exc)) from None
    X.remove_package(Path(s.EXPORT_DIR) / out.pop("storage_path"))       # after the commit, as for uploads
    return out
