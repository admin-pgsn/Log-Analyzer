"""Administration CLI (SEC-06): bootstrap users and verify the audit ledger.

    cd backend
    .venv\\Scripts\\python -m app.admin user-add --username admin --full-name "System Admin" --role admin
    .venv\\Scripts\\python -m app.admin verify-ledger
    .venv\\Scripts\\python -m app.admin demo-users [--reset] [--out ..\\data\\keys\\demo_accounts.txt]

``user-add`` reads the password interactively (twice, not echoed) or from stdin with
``--password-stdin``; it is never taken from the command line. Actions are audited as
``cli:<OS account>``: anyone who can run this has host and database access (README L-21).
"""
from __future__ import annotations

import argparse
import getpass
import secrets
import sys
from pathlib import Path

from sqlalchemy import text

from app.ipdr.config import ConfigurationError, Settings, get_settings
from app.ipdr.db import build_engine
from app.ipdr.models.reference import ROLE_CODES
from app.ipdr.security import accounts, audit, checkpoints, mfa
from app.ipdr.security.audit import Actor
from app.ipdr.security.passwords import PasswordPolicyError, check_policy, hash_password


DEMO_ACCOUNTS_FILE = Path(__file__).resolve().parents[2] / "data" / "keys" / "demo_accounts.txt"
# Owner decision 2026-11-11 (single dashboard): the demo signs in with one IPDR profile (role ipdr_user, every IPDR
# permission). A second officer exists only for the steps that need a different person (four-eyes activation of a
# parser definition; approving an unmask grant when UNMASK_REQUIRES_APPROVAL is on). (username, role, full name)
DEMO_ACCOUNTS = (("demo.officer", "ipdr_user", "Demo officer (IPDR)"),
                 ("demo.officer2", "ipdr_user", "Demo officer 2 (second person for four-eyes steps)"))
# The six per-role accounts used before 2026-11-11; ``demo-users --roles`` still creates them (role-mapping checks).
DEMO_ROLES = ("admin", "supervisor", "investigator", "analyst", "viewer", "auditor")
ROLE_ACCOUNTS = tuple((f"demo.{r}", r, f"Demo {r}") for r in DEMO_ROLES) + (
    ("demo.admin2", "admin", "Demo admin 2 (second administrator, synthetic)"),)


def _demo_password() -> str:
    while True:
        pw = "Demo-" + secrets.token_urlsafe(12) + "7a!"
        try:
            check_policy(pw)
            return pw
        except PasswordPolicyError:
            continue


def demo_users(conn, actor: Actor, *, reset: bool = False, roles: bool = False) -> dict:
    """Create the demo accounts (audited): the two single-profile officers, plus the per-role accounts with
    ``roles``. Existing accounts keep their password unless ``reset``. No case is created: uploading the case
    workbook opens its case. Returns {"passwords": {username: (password, role)}, "existing": [...]}."""
    passwords, existing = {}, []
    for name, role, full_name in DEMO_ACCOUNTS + (ROLE_ACCOUNTS if roles else ()):
        uid = conn.execute(text("SELECT id FROM app_user WHERE username = :u"), {"u": name}).scalar()
        if uid is None:
            pw = _demo_password()
            accounts.create_user(conn, actor, username=name, full_name=full_name, password=pw, roles=[role])
            passwords[name] = (pw, role)
        elif reset:
            pw = _demo_password()
            conn.execute(text("UPDATE app_user SET password_hash = :h, password_changed_at = date_trunc('second', now()), "
                              "failed_logins = 0, locked_until = NULL, is_active = true WHERE id = :u"),
                         {"h": hash_password(pw), "u": uid})
            audit.append(conn, actor, "user.password_reset", target_type="user", target_ref=name,
                         details={"reason": "demo-users --reset"})
            passwords[name] = (pw, role)
        else:
            existing.append(name)
    return {"passwords": passwords, "existing": existing}


EMBED_USER = "kh.embed"


def ensure_embed_user(conn, actor: Actor) -> str | None:
    """The main application opens IPDR for its own, already signed-in users through the embed token, which is issued
    for IPDR's first active account. A new installation has none, so create one (role ipdr_user) with a random password
    nobody is told: it is never used to sign in. Does nothing when any active account exists. Returns the name or None."""
    if conn.execute(text("SELECT 1 FROM app_user WHERE is_active = TRUE LIMIT 1")).first() is not None:
        return None
    accounts.create_user(conn, actor, username=EMBED_USER, full_name="Main application (embedded access)",
                         password=_demo_password(), roles=["ipdr_user"])
    return EMBED_USER


def write_demo_accounts(path: Path, passwords: dict) -> None:
    """Write the demo passwords to a git-ignored file (never printed)."""
    lines = ["IPDR Analysis - localhost demo accounts (synthetic data; git-ignored; delete when no longer needed)",
             "Sign in at http://127.0.0.1:8000/ , open Data intake and upload data\\demo\\IPDR_Demo_Case.xlsx "
             "(it opens case CYB-HYD-2026-0457).", ""]
    lines += [f"{u:<20} {pw:<26} {role}" for u, (pw, role) in passwords.items()]
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def main(argv: list[str] | None = None, settings: Settings | None = None, stdin=None) -> int:
    p = argparse.ArgumentParser(prog="python -m app.admin")
    sub = p.add_subparsers(dest="cmd", required=True)
    u = sub.add_parser("user-add", help="create a user")
    u.add_argument("--username", required=True)
    u.add_argument("--full-name", required=True)
    u.add_argument("--role", action="append", required=True, choices=ROLE_CODES, help="repeat for several roles")
    u.add_argument("--password-stdin", action="store_true", help="read the password from the first line of stdin")
    v = sub.add_parser("verify-ledger", help="recompute the audit hash chain")
    v.add_argument("--checkpoints", action="store_true", help="also check the signed checkpoints (SEC-19)")
    sub.add_parser("checkpoint", help="sign the ledger head and write a checkpoint file outside the database")
    r = sub.add_parser("mfa-reset", help="clear a user's authenticator (lost device; audited)")
    r.add_argument("--username", required=True)
    sub.add_parser("ensure-embed-user", help="new installation: create the account the main application opens IPDR with")
    d = sub.add_parser("demo-users", help="localhost demo: the single-profile officer accounts (passwords to a file)")
    d.add_argument("--out", type=Path, default=DEMO_ACCOUNTS_FILE, help="git-ignored file for the passwords")
    d.add_argument("--reset", action="store_true", help="set new passwords for demo accounts that already exist")
    d.add_argument("--roles", action="store_true", help="also create one account per role (demo.<role>, demo.admin2)")
    args = p.parse_args(argv)
    try:
        settings = settings or get_settings()
    except ConfigurationError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2
    actor = Actor(None, f"cli:{getpass.getuser()}"[:64])
    engine = build_engine(settings)
    try:
        if args.cmd == "user-add":
            if args.password_stdin:
                password = (stdin or sys.stdin).readline().rstrip("\r\n")
            else:
                password = getpass.getpass("Password: ")
                if password != getpass.getpass("Repeat password: "):
                    print("ERROR: passwords do not match", file=sys.stderr)
                    return 1
            with engine.begin() as conn:
                uid = accounts.create_user(conn, actor, username=args.username, full_name=args.full_name,
                                           password=password, roles=args.role)
            print(f"user {args.username.lower()} created (id {uid}, roles {', '.join(sorted(set(args.role)))})")
        elif args.cmd == "checkpoint":
            with engine.begin() as conn:
                cp = checkpoints.create(conn, actor, settings.CHECKPOINT_DIR, settings.CHECKPOINT_KEY)
            print(f"checkpoint at seq {cp['seq']} ({cp['entries']} entries), hash {cp['hash']}")
            print(f"  file {cp['file']}; key {cp['key_fingerprint'][:16]}... Copy the file to other media.")
        elif args.cmd == "ensure-embed-user":
            with engine.begin() as conn:
                name = ensure_embed_user(conn, actor)
            print(f"created {name}" if name else "an active IPDR account exists already: nothing to do")
        elif args.cmd == "demo-users":
            with engine.begin() as conn:
                result = demo_users(conn, actor, reset=args.reset, roles=args.roles)
            if result["passwords"]:
                write_demo_accounts(args.out, result["passwords"])
                print(f"passwords for {', '.join(result['passwords'])} written to {args.out}")
            for u in result["existing"]:
                print(f"{u} already exists (password unchanged; use --reset for a new one)")
        elif args.cmd == "mfa-reset":
            with engine.begin() as conn:
                uid = conn.execute(text("SELECT id FROM app_user WHERE username = :u"),
                                   {"u": args.username.strip().lower()}).scalar()
                if uid is None:
                    print(f"ERROR: no user {args.username!r}", file=sys.stderr)
                    return 1
                mfa.reset(conn, actor, uid, client_ip=None)
            print(f"MFA cleared for {args.username.lower()}; the user must enrol a new authenticator at next sign-in")
        elif args.checkpoints:
            with engine.begin() as conn:
                res = checkpoints.verify_all(conn, settings.CHECKPOINT_DIR, settings.CHECKPOINT_KEY)
                audit.append(conn, actor, "audit.verify", outcome="success" if res["valid"] else "error",
                             details={"valid": res["valid"], "entries": res["chain"]["entries"],
                                      "checkpoints": len(res["checkpoints"])})
            chain = res["chain"]
            print(f"chain {'OK' if chain['valid'] else 'BROKEN'}: {chain['entries']} entries")
            for c in res["checkpoints"]:
                state = "OK" if c["signature_ok"] and c["matches_ledger"] else f"FAILED: {c['problem']}"
                print(f"  {c['file']}: seq {c['seq']} {state}")
            if not res["checkpoints"]:
                print("  no checkpoint files (create one with: python -m app.admin checkpoint)")
            return 0 if res["valid"] else 1
        else:
            with engine.begin() as conn:
                result = audit.verify(conn)
                audit.append(conn, actor, "audit.verify", outcome="success" if result.valid else "error",
                             details={"valid": result.valid, "entries": result.entries})
            if result.valid:
                print(f"ledger OK: {result.entries} entries, head {result.head_hash}")
            else:
                b = result.first_break
                print(f"LEDGER BROKEN at seq {b['seq']}: {b['problem']} ({b['detail']}); "
                      f"{result.entries} entries verified before it")
                return 1
    except (accounts.AccountError, PasswordPolicyError, mfa.MfaError, audit.AuditError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    finally:
        engine.dispose()
    return 0


if __name__ == "__main__":
    sys.exit(main())
