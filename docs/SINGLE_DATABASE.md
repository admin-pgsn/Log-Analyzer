# One database, one schema per application

All applications now share the database `casesdb` (`POSTGRES_DB`). Each has its own schema:

| Schema | Application | Owner login | Runtime login(s) | Finds its tables through |
|---|---|---|---|---|
| `public` | Cases, documents, evidence, users | `caseuser` | `cm_runtime` / `caseapp` | default search path |
| `cdr` | CDR tables of the case application | `caseuser` | `cm_runtime` | schema name in its code |
| `ipdr` | IPDR Analysis | `ipdr_owner` | `ipdr_app` | role `search_path = ipdr, public` |
| `cdr_d1` | CDR import (D1) | `cdr_it_migrator` | `cdr_it_migrator` | role `search_path = cdr_d1` |
| `cdr_contract` | D1's read-only views for D2 and D3 | `cdr_it_migrator` | `cdr_it_d2`, `cdr_it_reader` (SELECT) | schema name in the views' names |
| `cdr_audit` | CDR audit trail (written by D2) | `caseuser` | `cdr_it_audit_w` (INSERT, SELECT), `cdr_it_audit_r` (SELECT) | role `search_path = cdr_audit` |
| `cdr_d3` | CDR towers and location (D3) | `d3_owner` | `d3_app` | role `search_path = cdr_d3, public` |

The applications' SQL names no schema. Each login finds its tables through a per-role `search_path`
(`ALTER ROLE ... IN DATABASE casesdb SET search_path`), which is set at every start by
`backend/scripts/db_schemas.py` (IPDR) and `backend/app/cdr/provisioning/provision.py` (CDR). Extensions live in `public`:
`vector`, `postgis` (D3), `pg_trgm` and `btree_gist` (IPDR indexes).

## Moving an existing installation (separate `ipdr`, `cdr_d1`, `cdr_audit`, `cdr_d3` databases)

1. Back up: `docker compose --profile backup run --rm backup` (and keep the folder).
2. Stop the application so nothing is written while copying:
   `docker compose --profile app stop web worker backend`
3. Preview, then copy and verify. The source databases are only read, never changed:
   ```
   docker compose exec -T -e DRY_RUN=1 db bash -s < deploy/consolidate-databases.sh   # writes the SQL, loads nothing
   docker compose exec -T db bash -s < deploy/consolidate-databases.sh                # copies, then compares row counts
   ```
   It stops with an error (and loads nothing of that database) if anything fails, and prints `ok` per table.
4. Set `IPDR_DB_NAME=casesdb` in `.env` (see `.env.example`), rebuild and start:
   `docker compose --profile app up -d --build`
5. Check the application (IPDR, CDR search and import, case search). The old databases are untouched fallbacks.
6. When satisfied: drop the old databases yourself (`DROP DATABASE ipdr;` and so on). Until then they are
   stale copies: nothing reads or writes them any more, so they fall behind.

Rollback before step 6: start the code from before this change (`git checkout` the previous version and
`docker compose --profile app up -d --build`) with `IPDR_DB_NAME=ipdr` in `.env`. It uses the old databases, which
this procedure never changed. Data written to the single database after the move is not copied back.

New installations need none of this: the first start creates everything in `casesdb`.

## What changed in the code

* `backend/app/cdr/provisioning/provision.py`, `common.py`: one database, one schema per service, per-role search paths; never
  creates a database or revokes `PUBLIC`'s `CONNECT` (that would lock the other applications out).
* `backend/scripts/db_schemas.py` (new, run before IPDR's migrations in the Docker start-up): IPDR's schema, logins, extensions.
* IPDR migrations 0004, 0020, 0024: the functions that pin `search_path = public` now name the schema the migration runs in.
* D1 view migrations: table schema from `D1_DB_SCHEMA` (default `public`); `cdr_contract` is created only if missing.
* The audit store check (now `backend/app/cdr/db/audit_store.py`; D2 became part of the main backend): see the next section.
* `deploy/backup.sh`, `restore.sh`: one `database.dump` with every schema; row counts per `schema.table`;
  separate dumps only for databases listed in `EXTRA_DATABASES`.

## Two trade-offs to know

* **Audit store.** The search & analytics part refuses to work if its audit store is the database that holds the CDR view. In one
  database the rule is now: the audit schema must differ from the CDR data schema (`AUDIT_DB_SCHEMA` and `DB_SCHEMA`, which the
  application sets from `cdr_audit` and `cdr_d1`, must both be set and differ), otherwise it still fails closed (answers 503). The protection is the schema plus its own INSERT-only login (the
  schema is closed to `PUBLIC`, triggers reject UPDATE/DELETE/TRUNCATE), not a separate database. A restore of the
  database replaces the audit trail together with everything else. If a policy needs the audit log in a database of
  its own, that needs a change to the provisioning (not done or tested here): keep `cdr_audit` as a separate database.

* **PostGIS in `public`.** D3's code names `public.geography`, so PostGIS must be in `public`. The case application's
  `cm_grant_runtime()` then also grants its runtime login `SELECT, INSERT, UPDATE` on PostGIS's `spatial_ref_sys`
  reference table.
