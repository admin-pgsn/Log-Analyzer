"""Signed audit-ledger checkpoints (SEC-19, ARCHITECTURE §7.3, README L-23).

The hash chain detects a changed, removed or reordered entry, but someone with the database owner password could
rewrite the whole chain consistently. A checkpoint fixes the ledger's position at a moment (last ``seq``, its
``hash``, the entry count) with an Ed25519 signature, in a file **outside the database** (``CHECKPOINT_DIR``). A
later rewrite of any entry up to that ``seq`` changes the hash at ``seq`` and no longer matches the checkpoint.

Files are only as safe as the place they are kept: copy them to other media (README §B.19). The checkpoint key is
separate from the export key (``CHECKPOINT_KEY``, git-ignored, prototype file key like L-40).
"""
from __future__ import annotations

import json
import os
import stat
from datetime import datetime, timezone
from pathlib import Path

from sqlalchemy import text
from sqlalchemy.engine import Connection

from app.ipdr.exports import signing
from app.ipdr.security import audit
from app.ipdr.security.audit import Actor

FORMAT = "ipdr-audit-checkpoint/1"


def _canonical(payload: dict) -> bytes:
    return json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def create(conn: Connection, actor: Actor, out_dir: Path, key_path: Path) -> dict:
    """Sign the current head of the ledger, write the checkpoint file, and record it in the ledger."""
    conn.execute(text("SELECT pg_advisory_xact_lock(:k)"), {"k": audit.LOCK_KEY})   # no append in between
    head = conn.execute(text("SELECT seq, hash FROM audit_ledger ORDER BY seq DESC LIMIT 1")).first()
    if head is None:
        raise audit.AuditError("the ledger is empty; nothing to checkpoint")
    entries = conn.execute(text("SELECT count(*) FROM audit_ledger")).scalar()
    key, _ = signing.ensure_key(key_path)
    pub = key.public_key()
    now = datetime.now(timezone.utc)
    payload = {"format": FORMAT, "seq": head.seq, "hash": head.hash, "entries": entries,
               "created_at": audit.ts(now), "key_fingerprint": signing.fingerprint(pub)}
    doc = {"checkpoint": payload, "signature": signing.sign(key, _canonical(payload)),
           "public_key": signing.public_pem(pub).decode()}
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    path = out / f"checkpoint_{head.seq:010d}_{now.strftime('%Y%m%dT%H%M%SZ')}.json"
    if path.exists():
        raise audit.AuditError(f"{path.name} already exists")
    path.write_text(json.dumps(doc, indent=2) + "\n", encoding="utf-8")
    os.chmod(path, stat.S_IREAD)
    audit.append(conn, actor, "audit.checkpoint", target_type="audit_checkpoint", target_ref=path.name,
                 details={"seq": head.seq, "hash": head.hash, "entries": entries,
                          "key_fingerprint": payload["key_fingerprint"]})
    return {"file": str(path), **payload}


def _trusted(key_path: Path):
    pub_file = signing.public_path(key_path)
    if pub_file.exists():
        return signing.load_public(pub_file.read_bytes())
    if Path(key_path).exists():
        return signing.ensure_key(key_path)[0].public_key()
    return None


def verify_all(conn: Connection, directory: Path, key_path: Path) -> dict:
    """Recompute the chain and check every checkpoint file against the trusted key and the current ledger."""
    chain = audit.verify(conn)
    trusted = _trusted(key_path)
    out = []
    files = sorted(Path(directory).glob("checkpoint_*.json")) if Path(directory).exists() else []
    for f in files:
        item = {"file": f.name, "seq": None, "hash": None, "created_at": None, "signature_ok": False,
                "matches_ledger": False, "problem": None}
        try:
            doc = json.loads(f.read_text(encoding="utf-8"))
            payload = doc["checkpoint"]
            item.update(seq=payload["seq"], hash=payload["hash"], created_at=payload["created_at"])
            if trusted is None:
                item["problem"] = "no trusted checkpoint key configured"
            elif payload.get("key_fingerprint") != signing.fingerprint(trusted):
                item["problem"] = "signed with a different key than the trusted checkpoint key"
            elif not signing.verify(trusted, _canonical(payload), doc["signature"]):
                item["problem"] = "signature invalid (file changed after signing)"
            else:
                item["signature_ok"] = True
                row = conn.execute(text("SELECT hash FROM audit_ledger WHERE seq = :s"), {"s": payload["seq"]}).first()
                if row is None:
                    item["problem"] = "the ledger has no entry with this seq (entries removed)"
                elif row.hash != payload["hash"]:
                    item["problem"] = "the ledger entry's hash differs (the chain was rewritten up to this point)"
                else:
                    item["matches_ledger"] = True
        except (OSError, ValueError, KeyError, TypeError) as exc:
            item["problem"] = f"unreadable checkpoint file ({type(exc).__name__})"
        out.append(item)
    ok = chain.valid and all(i["signature_ok"] and i["matches_ledger"] for i in out)
    return {"valid": ok, "chain": {"valid": chain.valid, "entries": chain.entries, "head_hash": chain.head_hash,
                                   "first_break": chain.first_break},
            "checkpoints": out, "key_fingerprint": signing.fingerprint(trusted) if trusted else None}
