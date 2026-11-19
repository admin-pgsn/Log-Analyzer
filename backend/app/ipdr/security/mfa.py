"""Second factor for login (SEC-19, ARCHITECTURE X-02): TOTP enrolment, verification, recovery codes, reset.

* The TOTP secret is stored **encrypted** (AES-256-GCM, the user id as associated data) with a local key file
  (``MFA_KEY``, created on first use, git-ignored). It is shown once at enrolment and never returned again.
* Enrolment is two steps: ``begin`` stores a pending secret, ``confirm`` checks one code, enables MFA and returns
  10 one-time recovery codes (stored as Argon2id hashes).
* A code is accepted for the current 30-second step ±1, and only for a step later than the last accepted one
  (replay protection). Wrong codes count toward the account lockout like wrong passwords.
* Every change is written to the audit ledger in the caller's transaction.
"""
from __future__ import annotations

import base64
import os
import secrets
from pathlib import Path

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from sqlalchemy import text
from sqlalchemy.engine import Connection

from app.ipdr.security import audit, totp
from app.ipdr.security.audit import Actor
from app.ipdr.security.passwords import hash_password, verify_password

RECOVERY_CODES = 10
_ALPHABET = "abcdefghjkmnpqrstuvwxyz23456789"          # no 0/o, 1/l/i


class MfaError(ValueError):
    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


# ------------------------------------------------------------------ secret encryption
def _key(path: Path) -> bytes:
    p = Path(path)
    if not p.exists():
        p.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(p, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "wb") as fh:
            fh.write(AESGCM.generate_key(bit_length=256))
    key = p.read_bytes()
    if len(key) != 32:
        raise MfaError(f"MFA key file {p} is not a 256-bit key", 500)
    return key


def encrypt_secret(key_path: Path, user_id: int, secret_b32: str) -> str:
    nonce = secrets.token_bytes(12)
    ct = AESGCM(_key(key_path)).encrypt(nonce, secret_b32.encode(), str(user_id).encode())
    return "v1:" + base64.b64encode(nonce + ct).decode()


def decrypt_secret(key_path: Path, user_id: int, blob: str) -> str:
    if not blob.startswith("v1:"):
        raise MfaError("unknown MFA secret format", 500)
    raw = base64.b64decode(blob[3:])
    try:
        return AESGCM(_key(key_path)).decrypt(raw[:12], raw[12:], str(user_id).encode()).decode()
    except InvalidTag:
        raise MfaError("the MFA secret cannot be decrypted with the configured key", 500) from None


# ------------------------------------------------------------------ status and enrolment
def status(conn: Connection, user_id: int) -> dict:
    u = conn.execute(text("SELECT mfa_enabled_at, mfa_pending_secret IS NOT NULL AS pending FROM app_user WHERE id = :u"),
                     {"u": user_id}).first()
    left = conn.execute(text("SELECT count(*) FROM mfa_recovery_code WHERE user_id = :u AND used_at IS NULL "
                             "AND revoked_at IS NULL"), {"u": user_id}).scalar()
    return {"enabled": u.mfa_enabled_at is not None, "enabled_at": u.mfa_enabled_at.isoformat() if u.mfa_enabled_at else None,
            "enrolment_pending": bool(u.pending), "recovery_codes_left": left}


def begin(conn: Connection, actor: Actor, user_id: int, username: str, *, key_path: Path, issuer: str,
          client_ip: str | None) -> dict:
    if conn.execute(text("SELECT mfa_enabled_at FROM app_user WHERE id = :u FOR UPDATE"), {"u": user_id}).scalar():
        raise MfaError("MFA is already enabled; disable it first to enrol a new authenticator", 409)
    secret = totp.new_secret()
    conn.execute(text("UPDATE app_user SET mfa_pending_secret = :s WHERE id = :u"),
                 {"s": encrypt_secret(key_path, user_id, secret), "u": user_id})
    audit.append(conn, actor, "auth.mfa_enrol_begin", target_type="user", target_ref=username, client_ip=client_ip)
    return {"secret": secret, "otpauth_uri": totp.otpauth_uri(secret, username, issuer),
            "digits": totp.DIGITS, "period": totp.STEP_S}


def _recovery_code() -> str:
    raw = "".join(secrets.choice(_ALPHABET) for _ in range(10))
    return f"{raw[:5]}-{raw[5:]}"


def confirm(conn: Connection, actor: Actor, user_id: int, username: str, code: str, *, key_path: Path,
            client_ip: str | None, now: float | None = None) -> list[str] | None:
    """Enable MFA and return the recovery codes, or return None for a wrong code. The denial is audited in this
    transaction, so the caller commits before reporting the error (raising here would roll the audit back)."""
    u = conn.execute(text("SELECT mfa_pending_secret, mfa_enabled_at FROM app_user WHERE id = :u FOR UPDATE"),
                     {"u": user_id}).first()
    if u.mfa_enabled_at is not None:
        raise MfaError("MFA is already enabled", 409)
    if u.mfa_pending_secret is None:
        raise MfaError("start the enrolment first", 409)
    step = totp.verify(decrypt_secret(key_path, user_id, u.mfa_pending_secret), code, now=now)
    if step is None:
        audit.append(conn, actor, "auth.mfa_enrol_confirm", outcome="denied", target_type="user", target_ref=username,
                     client_ip=client_ip, details={"reason": "bad_code"})
        return None
    codes = [_recovery_code() for _ in range(RECOVERY_CODES)]
    conn.execute(text("UPDATE app_user SET mfa_secret = mfa_pending_secret, mfa_pending_secret = NULL, "
                      "mfa_enabled_at = now(), mfa_last_step = :s WHERE id = :u"), {"s": step, "u": user_id})
    conn.execute(text("UPDATE mfa_recovery_code SET revoked_at = now() WHERE user_id = :u AND used_at IS NULL "
                      "AND revoked_at IS NULL"), {"u": user_id})
    for c in codes:
        conn.execute(text("INSERT INTO mfa_recovery_code (user_id, code_hash) VALUES (:u, :h)"),
                     {"u": user_id, "h": hash_password(c)})
    audit.append(conn, actor, "auth.mfa_enrol_confirm", target_type="user", target_ref=username, client_ip=client_ip,
                 details={"recovery_codes": RECOVERY_CODES})
    return codes


# ------------------------------------------------------------------ verification at login
def check(conn: Connection, user_id: int, *, code: str | None, recovery_code: str | None, key_path: Path,
          now: float | None = None) -> str | None:
    """Verify a TOTP code (replay-protected) or consume a recovery code. Returns the method, or None if wrong.
    Must run inside a transaction that holds the user row (``FOR UPDATE``)."""
    u = conn.execute(text("SELECT mfa_secret, mfa_last_step FROM app_user WHERE id = :u FOR UPDATE"),
                     {"u": user_id}).first()
    if u is None or u.mfa_secret is None:
        return None
    if code:
        step = totp.verify(decrypt_secret(key_path, user_id, u.mfa_secret), code, now=now)
        if step is None or (u.mfa_last_step is not None and step <= u.mfa_last_step):
            return None                                    # wrong, or a code already used (replay)
        conn.execute(text("UPDATE app_user SET mfa_last_step = :s WHERE id = :u"), {"s": step, "u": user_id})
        return "totp"
    if recovery_code:
        candidate = recovery_code.strip().lower()
        for row in conn.execute(text("SELECT id, code_hash FROM mfa_recovery_code WHERE user_id = :u AND used_at IS NULL "
                                     "AND revoked_at IS NULL ORDER BY id"), {"u": user_id}).all():
            if verify_password(row.code_hash, candidate):
                conn.execute(text("UPDATE mfa_recovery_code SET used_at = now() WHERE id = :i"), {"i": row.id})
                return "recovery_code"
    return None


# ------------------------------------------------------------------ disable and reset
def _clear(conn: Connection, user_id: int) -> None:
    conn.execute(text("UPDATE app_user SET mfa_secret = NULL, mfa_pending_secret = NULL, mfa_enabled_at = NULL, "
                      "mfa_last_step = NULL WHERE id = :u"), {"u": user_id})
    conn.execute(text("UPDATE mfa_recovery_code SET revoked_at = now() WHERE user_id = :u AND used_at IS NULL "
                      "AND revoked_at IS NULL"), {"u": user_id})


def disable(conn: Connection, actor: Actor, user_id: int, username: str, password: str, code: str, *, key_path: Path,
            client_ip: str | None, now: float | None = None) -> bool:
    """Turn MFA off; False (audited denial, caller commits then reports) for a wrong password or code."""
    h = conn.execute(text("SELECT password_hash FROM app_user WHERE id = :u FOR UPDATE"), {"u": user_id}).scalar_one()
    if not verify_password(h, password) or check(conn, user_id, code=code, recovery_code=None, key_path=key_path,
                                                 now=now) is None:
        audit.append(conn, actor, "auth.mfa_disable", outcome="denied", target_type="user", target_ref=username,
                     client_ip=client_ip, details={"reason": "bad_password_or_code"})
        return False
    _clear(conn, user_id)
    audit.append(conn, actor, "auth.mfa_disable", target_type="user", target_ref=username, client_ip=client_ip)
    return True


def reset(conn: Connection, actor: Actor, target_user_id: int, *, client_ip: str | None) -> str:
    """Administrator reset (lost device). Not for one's own account: a second person must do it."""
    if actor.user_id is not None and actor.user_id == target_user_id:
        raise MfaError("you cannot reset your own MFA; another administrator must do it", 403)
    name = conn.execute(text("SELECT username FROM app_user WHERE id = :u FOR UPDATE"), {"u": target_user_id}).scalar()
    if name is None:
        raise MfaError(f"no user {target_user_id}", 404)
    _clear(conn, target_user_id)
    audit.append(conn, actor, "auth.mfa_reset", target_type="user", target_ref=name, client_ip=client_ip)
    return name

