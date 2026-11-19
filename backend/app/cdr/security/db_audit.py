"""Database security audit for the application role (#18 / #31).

Checks that the connected (application) role cannot bypass evidence protection:
it must not own Developer 1's tables or trigger functions (an owner can drop
triggers), must not be able to UPDATE/DELETE/TRUNCATE evidence and custody rows, or
create objects in the schema. Secure ownership is set up by a DBA with
`backend/scripts/db/secure_roles.sql`.

Run:  python -m app.cdr.security.db_audit   (exit code 1 if findings)
"""

import sys

from sqlalchemy import Connection, text

PROTECTED_TABLES = ("import_batches", "source_files", "cdr_records", "validation_errors",
                    "duplicate_detections", "custody_events", "record_identities",
                    "case_registry", "case_access")
TRIGGER_FUNCTIONS = ("custody_events_reject_modification", "source_files_protect_evidence")
# (table, privilege) pairs the application role must NOT hold.
FORBIDDEN_PRIVILEGES = (
    *[(t, "DELETE") for t in PROTECTED_TABLES],
    *[(t, "TRUNCATE") for t in PROTECTED_TABLES],
    ("custody_events", "UPDATE"),
    ("cdr_records", "UPDATE"),
    ("validation_errors", "UPDATE"),
    ("duplicate_detections", "UPDATE"),
    ("record_identities", "UPDATE"),
    ("case_registry", "UPDATE"),
    ("case_access", "UPDATE"),
)


def audit_database_security(connection: Connection) -> list[str]:
    findings: list[str] = []
    rows = connection.execute(text(
        "SELECT c.relname FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
        "WHERE n.nspname = current_schema() AND c.relname = ANY(:t) "
        "AND pg_has_role(current_user, c.relowner, 'USAGE')"
    ), {"t": list(PROTECTED_TABLES)}).scalars().all()
    findings += [f"application role owns table {name}" for name in sorted(rows)]

    rows = connection.execute(text(
        "SELECT p.proname FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace "
        "WHERE n.nspname = current_schema() AND p.proname = ANY(:f) "
        "AND pg_has_role(current_user, p.proowner, 'USAGE')"
    ), {"f": list(TRIGGER_FUNCTIONS)}).scalars().all()
    findings += [f"application role owns function {name}" for name in sorted(rows)]

    for table, privilege in FORBIDDEN_PRIVILEGES:
        held = connection.execute(
            text("SELECT to_regclass(:t) IS NOT NULL AND has_table_privilege(:t, :p)"),
            {"t": table, "p": privilege},
        ).scalar_one()
        if held:
            findings.append(f"application role has {privilege} on {table}")

    if connection.execute(text("SELECT has_schema_privilege(current_schema(), 'CREATE')")).scalar_one():
        findings.append("application role can CREATE objects in the schema")
    return findings


def main() -> int:
    from app.cdr.db.session import get_engine

    with get_engine().connect() as connection:
        findings = audit_database_security(connection)
    if not findings:
        print("OK: application role cannot bypass evidence protection.")
        return 0
    print("INSECURE database ownership/privileges:")
    for finding in findings:
        print(f"  - {finding}")
    print("Fix: have a DBA run backend/scripts/db/secure_roles.sql (see docs/03).")
    return 1


if __name__ == "__main__":
    sys.exit(main())
