"""Command line for export packages (SEC-13).

    cd backend
    .venv\\Scripts\\python -m app.exports keygen            # create the Ed25519 signing key if absent; print fingerprint
    .venv\\Scripts\\python -m app.exports verify <package directory | export id> [--public-key <pem>]
    .venv\\Scripts\\python -m app.exports list

``verify`` re-hashes every file listed in the manifest and checks the Ed25519 signature against the
system public key (or ``--public-key``, e.g. the key a recipient received separately). It exits 1 if
anything does not match. Exports are created through the API (case, permission, masking, audit).
"""
from __future__ import annotations

import argparse
import getpass
import json
import sys
from pathlib import Path

from sqlalchemy import text
from sqlalchemy.exc import OperationalError

from app.ipdr.config import ConfigurationError, Settings, get_settings
from app.ipdr.db import build_engine
from app.ipdr.exports import signing
from app.ipdr.exports.service import verify_package
from app.ipdr.security import audit
from app.ipdr.security.audit import Actor


def main(argv: list[str] | None = None, settings: Settings | None = None) -> int:
    p = argparse.ArgumentParser(prog="python -m app.exports", description="Export packages: signing key and verification")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("keygen", help="create the signing key if it does not exist")
    v = sub.add_parser("verify", help="verify a package directory or an export id")
    v.add_argument("target")
    v.add_argument("--public-key", type=Path, help="trusted public key PEM (default: the system key)")
    sub.add_parser("list", help="list exports")
    args = p.parse_args(argv)
    try:
        settings = settings or get_settings()
    except ConfigurationError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2
    if args.cmd == "keygen":
        key, created = signing.ensure_key(settings.EXPORT_SIGNING_KEY)
        fp = signing.fingerprint(key.public_key())
        if created:
            engine = build_engine(settings)
            try:
                with engine.begin() as conn:
                    audit.append(conn, Actor(None, f"cli:{getpass.getuser()}"[:64]), "export.keygen",
                                 target_type="signing_key", target_ref=fp, details={"algorithm": "Ed25519", "fingerprint": fp})
            finally:
                engine.dispose()
        print(f"{'created' if created else 'existing'} Ed25519 signing key {settings.EXPORT_SIGNING_KEY}")
        print(f"public key {signing.public_path(settings.EXPORT_SIGNING_KEY)}  fingerprint {fp}")
        return 0
    if args.cmd == "verify":
        target = Path(args.target)
        if not target.is_dir():
            target = Path(settings.EXPORT_DIR) / args.target
        pem_path = args.public_key or signing.public_path(settings.EXPORT_SIGNING_KEY)
        pem = pem_path.read_bytes() if pem_path.exists() else None
        r = verify_package(target, pem)
        print(json.dumps({k: r[k] for k in ("valid", "signature_ok", "export_id", "manifest_sha256", "key_fingerprint",
                                            "problems")}, indent=2))
        for f in r["files"]:
            print(f"  {'OK ' if f['ok'] else 'BAD'} {f['name']}  {f['sha256']}")
        return 0 if r["valid"] else 1
    engine = build_engine(settings)
    try:
        with engine.connect() as conn:
            for r in conn.execute(text("SELECT e.id, e.created_at, c.case_ref, e.source_type, e.format, e.row_count, "
                                       "e.masked, e.manifest_sha256 FROM exports e JOIN case_links c ON c.id = e.case_id "
                                       "ORDER BY e.created_at")):
                print(f"{r.id}  {r.created_at:%Y-%m-%d %H:%M}  {r.case_ref:<20} {r.source_type:<20} {r.format:<4} "
                      f"rows {r.row_count:>6} {'masked' if r.masked else 'UNMASKED'}  {r.manifest_sha256[:16]}…")
    except OperationalError:
        print("ERROR: database unavailable", file=sys.stderr)
        return 1
    finally:
        engine.dispose()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
