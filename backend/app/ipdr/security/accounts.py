"""Users, login with lockout, cases and unmask grants. Every state change is written to the audit
ledger in the same transaction (``app.security.audit``)."""
from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from sqlalchemy import Engine, text
from sqlalchemy.engine import Connection

from app.ipdr.models.reference import ROLE_CODES
from app.ipdr.security import audit
from app.ipdr.security.audit import Actor
from app.ipdr.security.passwords import check_policy, hash_password, needs_rehash, verify_password
from app.ipdr.security.permissions import permissions_for


class AccountError(ValueError):
    """Business-rule violation (bad input, conflict); safe to show to the caller."""

    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


class AuthenticationFailed(Exception):
    """Login refused. The message is deliberately generic; the audit record has the reason."""


@dataclass(frozen=True)
class Principal:
    user_id: int
    username: str
    full_name: str
    roles: frozenset[str]
    permissions: frozenset[str]
    mfa_enabled: bool = False      # SEC-19: an authenticator is enrolled
    mfa_verified: bool = False     # the token was issued after a verified second factor
    mfa_required: bool = False     # one of the user's roles is in MFA_REQUIRED_ROLES
    allowed_cases: frozenset[str] | None = None   # embedded use: only these case refs (None = every case)

    def may_open(self, case_ref: str | None) -> bool:
        """False when the token was limited by the embedding application to cases that do not include ``case_ref``."""
        return self.allowed_cases is None or (case_ref or "").strip() in self.allowed_cases

    @property
    def actor(self) -> Actor:
        return Actor(self.user_id, self.username)

    @property
    def mfa_ok(self) -> bool:
        """May use permission-protected endpoints: MFA verified, or neither enrolled nor required."""
        return self.mfa_verified or (not self.mfa_enabled and not self.mfa_required)


def _roles(conn: Connection, user_id: int) -> frozenset[str]:
    return frozenset(conn.execute(text("SELECT r.code FROM user_role ur JOIN app_role r ON r.id = ur.role_id "
                                       "WHERE ur.user_id = :u"), {"u": user_id}).scalars())


def load_principal(conn: Connection, user_id: int, issued_at: datetime, *, mfa: bool = False,
                   required_roles: frozenset[str] = frozenset(),
                   allowed_cases: frozenset[str] | None = None) -> Principal | None:
    """Current state of a token's user, or None when the token must no longer be accepted."""
    u = conn.execute(text("SELECT id, username, full_name, is_active, password_changed_at, mfa_enabled_at "
                          "FROM app_user WHERE id = :u"), {"u": user_id}).first()
    if u is None or not u.is_active:
        return None
    if issued_at < u.password_changed_at.replace(microsecond=0):
        return None                                   # issued before the last password change
    roles = _roles(conn, u.id)
    enabled = u.mfa_enabled_at is not None
    return Principal(u.id, u.username, u.full_name, roles, permissions_for(roles), mfa_enabled=enabled,
                     mfa_verified=mfa and enabled, mfa_required=bool(roles & required_roles),
                     allowed_cases=allowed_cases)


# ------------------------------------------------------------------ users
def _validate_roles(roles) -> list[str]:
    roles = sorted(set(roles))
    unknown = [r for r in roles if r not in ROLE_CODES]
    if unknown or not roles:
        raise AccountError(f"roles must be a non-empty subset of {', '.join(ROLE_CODES)}")
    return roles


def create_user(conn: Connection, actor: Actor, *, username: str, full_name: str, password: str, roles,
                client_ip: str | None = None) -> int:
    username = username.strip().lower()
    roles = _validate_roles(roles)
    check_policy(password, username)
    if conn.execute(text("SELECT 1 FROM app_user WHERE username = :n"), {"n": username}).first():
        raise AccountError(f"user {username!r} already exists", 409)
    uid = conn.execute(text("INSERT INTO app_user (username, full_name, password_hash) VALUES (:n, :f, :h) RETURNING id"),
                       {"n": username, "f": full_name.strip(), "h": hash_password(password)}).scalar_one()
    _set_roles(conn, uid, roles, actor)
    audit.append(conn, actor, "user.create", target_type="user", target_ref=username, client_ip=client_ip,
                 details={"user_id": uid, "roles": roles})
    return uid


def _set_roles(conn: Connection, user_id: int, roles: list[str], actor: Actor) -> None:
    conn.execute(text("DELETE FROM user_role WHERE user_id = :u"), {"u": user_id})
    conn.execute(text("INSERT INTO user_role (user_id, role_id, granted_by) SELECT :u, id, :by FROM app_role "
                      "WHERE code = ANY(:roles)"), {"u": user_id, "by": actor.user_id, "roles": roles})


def update_user(conn: Connection, actor: Actor, user_id: int, *, is_active: bool | None = None, roles=None,
                client_ip: str | None = None) -> None:
    u = conn.execute(text("SELECT username, is_active FROM app_user WHERE id = :u FOR UPDATE"), {"u": user_id}).first()
    if u is None:
        raise AccountError("unknown user", 404)
    changes: dict = {}
    if roles is not None:
        roles = _validate_roles(roles)
        if user_id == actor.user_id and "admin" not in roles:
            raise AccountError("you cannot remove your own admin role", 409)
        _set_roles(conn, user_id, roles, actor)
        changes["roles"] = roles
    if is_active is not None and is_active != u.is_active:
        if user_id == actor.user_id and not is_active:
            raise AccountError("you cannot deactivate your own account", 409)
        conn.execute(text("UPDATE app_user SET is_active = :a WHERE id = :u"), {"a": is_active, "u": user_id})
        changes["is_active"] = is_active
    if changes:
        audit.append(conn, actor, "user.update", target_type="user", target_ref=u.username, client_ip=client_ip,
                     details={"user_id": user_id, **changes})


def list_users(conn: Connection) -> list[dict]:
    rows = conn.execute(text(
        "SELECT u.id, u.username, u.full_name, u.is_active, u.last_login_at, u.locked_until, "
        "coalesce(array_agg(r.code ORDER BY r.code) FILTER (WHERE r.code IS NOT NULL), '{}') AS roles "
        "FROM app_user u LEFT JOIN user_role ur ON ur.user_id = u.id LEFT JOIN app_role r ON r.id = ur.role_id "
        "GROUP BY u.id ORDER BY u.id")).all()
    return [dict(r._mapping) for r in rows]


def authenticate(engine: Engine, username: str, password: str, *, client_ip: str | None, max_failures: int,
                 lock_minutes: int) -> Principal:
    """Verify credentials with lockout. Failures are committed (counter + audit) before raising."""
    username = (username or "").strip().lower()
    now = datetime.now(timezone.utc)
    with engine.begin() as conn:
        u = conn.execute(text("SELECT id, username, full_name, password_hash, is_active, failed_logins, locked_until "
                              "FROM app_user WHERE username = :n FOR UPDATE"), {"n": username}).first()
        anon = Actor(None, username[:64] or "(empty)")
        if u is None:
            verify_password(None, password)              # equalise timing
            audit.append(conn, anon, "auth.login", outcome="denied", client_ip=client_ip,
                         details={"reason": "unknown_user"})
            reason = "unknown_user"
        elif u.locked_until is not None and u.locked_until > now:
            audit.append(conn, Actor(u.id, u.username), "auth.login", outcome="denied", client_ip=client_ip,
                         details={"reason": "locked", "locked_until": audit.ts(u.locked_until)})
            reason = "locked"
        elif not verify_password(u.password_hash, password):
            failures = u.failed_logins + 1
            locked = failures >= max_failures
            conn.execute(text("UPDATE app_user SET failed_logins = :f, locked_until = :l WHERE id = :u"),
                         {"f": 0 if locked else failures, "l": now + timedelta(minutes=lock_minutes) if locked else None,
                          "u": u.id})
            audit.append(conn, Actor(u.id, u.username), "auth.login", outcome="denied", client_ip=client_ip,
                         details={"reason": "bad_password", "failures": failures, "locked": locked})
            reason = "bad_password"
        elif not u.is_active:
            audit.append(conn, Actor(u.id, u.username), "auth.login", outcome="denied", client_ip=client_ip,
                         details={"reason": "inactive"})
            reason = "inactive"
        else:
            new_hash = hash_password(password) if needs_rehash(u.password_hash) else u.password_hash
            enabled = conn.execute(text("SELECT mfa_enabled_at IS NOT NULL FROM app_user WHERE id = :u"),
                                   {"u": u.id}).scalar()
            if enabled:
                # SEC-19: the failure counter is reset only when the second factor succeeds; otherwise someone
                # with the password could try codes without limit by signing in again before each guess.
                conn.execute(text("UPDATE app_user SET password_hash = :h WHERE id = :u"), {"h": new_hash, "u": u.id})
            else:
                conn.execute(text("UPDATE app_user SET failed_logins = 0, locked_until = NULL, last_login_at = :t, "
                                  "password_hash = :h WHERE id = :u"), {"t": now, "h": new_hash, "u": u.id})
            roles = _roles(conn, u.id)
            audit.append(conn, Actor(u.id, u.username), "auth.login", client_ip=client_ip,
                         details={"roles": sorted(roles), **({"step": "password", "mfa": "pending"} if enabled else {})})
            return Principal(u.id, u.username, u.full_name, roles, permissions_for(roles), mfa_enabled=enabled)
    raise AuthenticationFailed(reason)


def authenticate_second_factor(engine: Engine, user_id: int, *, code: str | None, recovery_code: str | None,
                               key_path, client_ip: str | None, max_failures: int, lock_minutes: int) -> Principal:
    """Second login step (SEC-19). A wrong code counts toward the lockout like a wrong password."""
    from app.ipdr.security import mfa as mfa_mod
    now = datetime.now(timezone.utc)
    with engine.begin() as conn:
        u = conn.execute(text("SELECT id, username, full_name, is_active, failed_logins, locked_until, mfa_enabled_at "
                              "FROM app_user WHERE id = :u FOR UPDATE"), {"u": user_id}).first()
        actor = Actor(u.id, u.username) if u else Actor(None, "(unknown)")
        if u is None or not u.is_active or u.mfa_enabled_at is None:
            reason = "not_applicable"
        elif u.locked_until is not None and u.locked_until > now:
            reason = "locked"
        else:
            method = mfa_mod.check(conn, u.id, code=code, recovery_code=recovery_code, key_path=key_path)
            if method is not None:
                conn.execute(text("UPDATE app_user SET failed_logins = 0, locked_until = NULL, last_login_at = :t "
                                  "WHERE id = :u"), {"t": now, "u": u.id})
                roles = _roles(conn, u.id)
                left = conn.execute(text("SELECT count(*) FROM mfa_recovery_code WHERE user_id = :u AND used_at IS NULL "
                                         "AND revoked_at IS NULL"), {"u": u.id}).scalar()
                audit.append(conn, actor, "auth.login_mfa", client_ip=client_ip,
                             details={"method": method, "recovery_codes_left": left})
                return Principal(u.id, u.username, u.full_name, roles, permissions_for(roles), mfa_enabled=True,
                                 mfa_verified=True)
            failures = u.failed_logins + 1
            locked = failures >= max_failures
            conn.execute(text("UPDATE app_user SET failed_logins = :f, locked_until = :l WHERE id = :u"),
                         {"f": 0 if locked else failures, "l": now + timedelta(minutes=lock_minutes) if locked else None,
                          "u": u.id})
            reason = "bad_code"
            audit.append(conn, actor, "auth.login_mfa", outcome="denied", client_ip=client_ip,
                         details={"reason": reason, "failures": failures, "locked": locked,
                                  "method": "recovery_code" if recovery_code and not code else "totp"})
        if reason != "bad_code":
            audit.append(conn, actor, "auth.login_mfa", outcome="denied", client_ip=client_ip, details={"reason": reason})
    raise AuthenticationFailed(reason)


def change_password(engine: Engine, principal: Principal, current: str, new: str, *, client_ip: str | None) -> None:
    with engine.begin() as conn:
        h = conn.execute(text("SELECT password_hash FROM app_user WHERE id = :u FOR UPDATE"),
                         {"u": principal.user_id}).scalar_one()
        if not verify_password(h, current):
            audit.append(conn, principal.actor, "auth.password_change", outcome="denied", client_ip=client_ip,
                         details={"reason": "bad_current_password"})
            ok = False
        else:
            if new == current:
                raise AccountError("the new password must differ from the current one")
            check_policy(new, principal.username)
            # Truncate to whole seconds: JWT 'iat' has second resolution, so tokens issued after this
            # change (iat >= this second) stay valid while older ones are refused.
            conn.execute(text("UPDATE app_user SET password_hash = :h, password_changed_at = date_trunc('second', now()) "
                              "WHERE id = :u"), {"h": hash_password(new), "u": principal.user_id})
            audit.append(conn, principal.actor, "auth.password_change", client_ip=client_ip)
            ok = True
    if not ok:
        raise AccountError("current password is wrong", 403)


# ------------------------------------------------------------------ cases
def create_case(conn: Connection, principal: Principal, case_ref: str, title: str, client_ip: str | None) -> int:
    case_ref = case_ref.strip()
    if conn.execute(text("SELECT 1 FROM case_links WHERE case_ref = :c"), {"c": case_ref}).first():
        raise AccountError(f"case {case_ref!r} already exists", 409)
    cid = conn.execute(text("INSERT INTO case_links (case_ref, title, created_by) VALUES (:c, :t, :u) RETURNING id"),
                       {"c": case_ref, "t": title.strip(), "u": principal.user_id}).scalar_one()
    audit.append(conn, principal.actor, "case.create", target_type="case", target_ref=case_ref, case_ref=case_ref,
                 client_ip=client_ip, details={"case_id": cid})
    return cid


def close_case(conn: Connection, principal: Principal, case_ref: str, client_ip: str | None) -> None:
    done = conn.execute(text("UPDATE case_links SET status = 'closed', closed_at = now(), closed_by = :u "
                             "WHERE case_ref = :c AND status = 'open' RETURNING id"),
                        {"u": principal.user_id, "c": case_ref}).first()
    if done is None:
        raise AccountError(f"no open case {case_ref!r}", 404)
    audit.append(conn, principal.actor, "case.close", target_type="case", target_ref=case_ref, case_ref=case_ref,
                 client_ip=client_ip)


def list_cases(conn: Connection) -> list[dict]:
    return [dict(r._mapping) for r in conn.execute(text(
        "SELECT c.case_ref, c.title, c.status, c.created_at, u.username AS created_by, c.closed_at "
        "FROM case_links c JOIN app_user u ON u.id = c.created_by ORDER BY c.id DESC")).all()]


# ------------------------------------------------------------------ unmask grants
def request_grant(conn: Connection, principal: Principal, case_ref: str, justification: str, minutes: int, *,
                  max_minutes: int, approval_required: bool, client_ip: str | None) -> dict:
    if not 1 <= minutes <= max_minutes:
        raise AccountError(f"duration must be 1-{max_minutes} minutes")
    if len(justification.strip()) < 20:
        raise AccountError("justification must be at least 20 characters")
    case = conn.execute(text("SELECT id, status FROM case_links WHERE case_ref = :c"), {"c": case_ref}).first()
    if case is None or case.status != "open":
        raise AccountError(f"no open case {case_ref!r}", 404)
    g = conn.execute(text("INSERT INTO unmask_grants (user_id, case_id, justification, expires_at) "
                          "VALUES (:u, :c, :j, now() + make_interval(mins => :m)) RETURNING id, requested_at, expires_at"),
                     {"u": principal.user_id, "c": case.id, "j": justification.strip(), "m": minutes}).first()
    audit.append(conn, principal.actor, "unmask.request", target_type="unmask_grant", target_ref=str(g.id),
                 case_ref=case_ref, justification=justification.strip(), client_ip=client_ip,
                 details={"minutes": minutes, "approval_required": approval_required})
    return {"id": g.id, "case_ref": case_ref, "requested_at": g.requested_at, "expires_at": g.expires_at,
            "status": "pending_approval" if approval_required else "active"}


def _grant_row(conn: Connection, grant_id: uuid.UUID):
    g = conn.execute(text("SELECT g.*, c.case_ref FROM unmask_grants g JOIN case_links c ON c.id = g.case_id "
                          "WHERE g.id = :g FOR UPDATE OF g"), {"g": grant_id}).first()
    if g is None:
        raise AccountError("unknown grant", 404)
    return g


def approve_grant(conn: Connection, principal: Principal, grant_id: uuid.UUID, client_ip: str | None) -> None:
    g = _grant_row(conn, grant_id)
    if g.user_id == principal.user_id:
        raise AccountError("you cannot approve your own unmask grant", 403)
    if g.revoked_at is not None or g.approved_by is not None:
        raise AccountError("grant is already approved or revoked", 409)
    conn.execute(text("UPDATE unmask_grants SET approved_by = :u, approved_at = now() WHERE id = :g"),
                 {"u": principal.user_id, "g": grant_id})
    audit.append(conn, principal.actor, "unmask.approve", target_type="unmask_grant", target_ref=str(grant_id),
                 case_ref=g.case_ref, client_ip=client_ip, details={"grantee_user_id": g.user_id})


def revoke_grant(conn: Connection, principal: Principal, grant_id: uuid.UUID, *, may_revoke_others: bool,
                 client_ip: str | None) -> None:
    g = _grant_row(conn, grant_id)
    if g.user_id != principal.user_id and not may_revoke_others:
        raise AccountError("you can only revoke your own grants", 403)
    if g.revoked_at is not None:
        raise AccountError("grant is already revoked", 409)
    conn.execute(text("UPDATE unmask_grants SET revoked_by = :u, revoked_at = now() WHERE id = :g"),
                 {"u": principal.user_id, "g": grant_id})
    audit.append(conn, principal.actor, "unmask.revoke", target_type="unmask_grant", target_ref=str(grant_id),
                 case_ref=g.case_ref, client_ip=client_ip, details={"grantee_user_id": g.user_id})


def list_grants(conn: Connection, user_id: int | None) -> list[dict]:
    rows = conn.execute(text(
        "SELECT g.id, u.username, c.case_ref, g.justification, g.requested_at, g.expires_at, g.approved_at, "
        "a.username AS approved_by, g.revoked_at, "
        "CASE WHEN g.revoked_at IS NOT NULL THEN 'revoked' WHEN g.expires_at <= now() THEN 'expired' "
        "     WHEN c.status <> 'open' THEN 'case_closed' WHEN g.approved_by IS NULL THEN 'unapproved' "
        "     ELSE 'approved' END AS state "
        "FROM unmask_grants g JOIN app_user u ON u.id = g.user_id JOIN case_links c ON c.id = g.case_id "
        "LEFT JOIN app_user a ON a.id = g.approved_by "
        "WHERE (CAST(:u AS bigint) IS NULL OR g.user_id = :u) ORDER BY g.requested_at DESC"), {"u": user_id}).all()
    return [dict(r._mapping) for r in rows]
