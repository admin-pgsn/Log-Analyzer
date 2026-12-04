# One database, one schema per application

All applications now share the database `casesdb` (`POSTGRES_DB`). Each has its own schema:

| Schema | Application | Owner login | Runtime login(s) | Finds its tables through |
|---|---|---|---|---|
| `public` | Cases, documents, evidence, users | `caseuser` | `cm_runtime` / `caseapp` | default search path |
| `ipdr` | IPDR Analysis | `ipdr_owner` | `ipdr_app` | role `search_path = ipdr, public` |
| `cdr` | CDR Analysis, all of it: the import tables (D1) and D1's read-only views for D2 and D3, the audit trail (written by D2), the towers and location tables (D3) | `cdr_it_migrator` (import), `d3_owner` (location), the admin login (audit); the schema itself: the admin login | `cdr_it_migrator`, `cdr_it_d2` / `cdr_it_reader` (SELECT on the views), `cdr_it_audit_w` (INSERT, SELECT), `cdr_it_audit_r` (SELECT), `d3_app` | role `search_path = cdr` (`cdr, public` for D3) |

CDR used to be four schemas (`cdr_d1`, `cdr_contract`, `cdr_audit`, `cdr_d3`) and, before that, a first unused set of tables
in a schema also called `cdr`. They are one schema now, like IPDR. `backend/app/cdr/provisioning/provision.py` (step 3a) moves
an older database over at the next start: `ALTER ... SET SCHEMA`, so no row is copied, changed or lost (rows, indexes,
constraints, triggers and privileges move with their table), the two migration-history tables become
`alembic_version_import` and `alembic_version_location`, and the empty old schemas are dropped. Main migration `0029` retires the
four empty tables of the first design (it refuses to if one of them holds a row).

Optionally, one login for the whole application: set `KH_DB_USER` and `KH_DB_PASSWORD` and every part connects as that login
(created by provisioning step 6: not a superuser, no CREATE, SELECT and INSERT on the import tables, UPDATE of their processing
columns only, and the rights of the parts' own logins on the rest). Unset: each part keeps its own login, as before.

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

* `backend/app/cdr/provisioning/provision.py`, `common.py`: one database, one schema per application (`ipdr`, `cdr`), per-role
  search paths; never creates a database or revokes `PUBLIC`'s `CONNECT` (that would lock the other applications out).
* `backend/scripts/db_schemas.py` (new, run before IPDR's migrations in the Docker start-up): IPDR's schema, logins, extensions.
* IPDR migrations 0004, 0020, 0024: the functions that pin `search_path = public` now name the schema the migration runs in.
* D1 view migrations: table schema from `D1_DB_SCHEMA` (default `public`; the application sets `cdr`); the views are in the CDR
  schema too.
* The audit store check (now `backend/app/cdr/db/audit_store.py`; D2 became part of the main backend): see the next section.
* `deploy/backup.sh`, `restore.sh`: one `database.dump` with every schema; row counts per `schema.table`;
  separate dumps only for databases listed in `EXTRA_DATABASES`.

## Two trade-offs to know

* **Audit store.** The search & analytics part refuses to work if its audit store is the database that holds the CDR view unless
  the schema of each is named (`AUDIT_DB_SCHEMA` and `DB_SCHEMA`, both set by the application, both `cdr`), otherwise it still fails
  closed (answers 503). Until CDR became one schema the two had to differ; now the audit store is its own tables of the one CDR
  schema (`audit_events`, `analysis_custody_events`, `number_label_events`), which hold no CDR data. The protection is the
  tables' own triggers (they reject UPDATE, DELETE and TRUNCATE) and rights (no login the application uses may update or delete
  them), not a separate schema. A restore of the database replaces the audit trail together with everything else. If a policy
  needs the audit log in a database of its own, that needs a change to the provisioning (not done or tested here).

* **PostGIS in `public`.** D3's code names `public.geography`, so PostGIS must be in `public`. The case application's
  `cm_grant_runtime()` then also grants its runtime login `SELECT, INSERT, UPDATE` on PostGIS's `spatial_ref_sys`
  reference table.
