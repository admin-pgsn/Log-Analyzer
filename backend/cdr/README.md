# backend/cdr - the CDR backends

> **Status: being merged into the main backend, one service at a time.**
> **D1 (import) is done:** its code is `backend/app/cdr/` (api, core, db, models, parsers, schemas, security, services, utils,
> `asn1_profiles/`), its migrations `backend/cdr_alembic/import/`. It runs inside the main application (mounted at
> `/api/cdr/proxy/d1`, behind the CDR session checks in `app/cdr/api/session_guard.py`), not as a process of its own: no
> `CDR_D1_PORT`, no token, no `d1/` folder here. Its settings come from the main settings
> (`app.cdr.core.config.settings_from_application`); its tests are `backend/tests/test_cdr_import_inprocess.py`.
> **D2 and D3 below are still sidecars** and this file describes them as they are until they are merged too.

Vendored copies of the three CDR Analysis backends, plus env-driven launchers and idempotent database
provisioning. The host app starts them as loopback processes, reverse-proxies browser calls to them and injects
credentials. **No CDR feature was changed**; nothing under `d1/app`, `d2/app`, `d3/app` was edited.

| Folder | Source (copied, not modified at the origin) | Process | Port env |
|---|---|---|---|
| ~~`d1/`~~ | merged into `backend/app/cdr` (see the status above) | in the main application | - |
| `d2/` | `CDR_Investigation_System/backend/app` + `database/` (D2 search/analytics API) | `runner/run_d2.py` | `CDR_D2_PORT` |
| `d3/` | `d3-location-investigation/backend` (D3 location API) | `runner/run_d3.py` | `CDR_D3_PORT`, `CDR_D3_TOKEN_PORT` |

Provenance: CDR Analysis project (Developer 1 / 2 / 3 deliverables) as of 2026-11-18, copied from the user's working
tree `D:\CDR_Analysis`. The originals carry no LICENSE file; the code is the project owner's own work and is
vendored here unchanged. All three packages are called `app`, so every launcher runs in **its own process** with its
own `sys.path` and working directory (as `serve_d*.py` of the reference "isolated integration stack" did).

## Environment contract (the only configuration; set by the host supervisor)

| Variable | Meaning |
|---|---|
| `CDR_SECRET` | master secret; every role password and key is derived from it (below) |
| `CDR_DB_HOST`, `CDR_DB_PORT` | the PostgreSQL instance (PostGIS must be installable) |
| `CDR_DB_ADMIN_USER`, `CDR_DB_ADMIN_PASSWORD` | superuser; used **only** by `provision.py` |
| `CDR_DATA_DIR` | writable folder: `d1-evidence/`, `d1-spool/`, `d3-store/`, `d3-dev-keyring.json`, `d3-subjects.jsonl` |
| `CDR_D2_PORT`, `CDR_D3_PORT`, `CDR_D3_TOKEN_PORT` | loopback ports (all bound to 127.0.0.1) |
| `CDR_PROFILE` | `india` (default) or `nepal`: D1 `in-msisdn.v1`/`Asia/Kolkata` or `np-msisdn.v1`/`Asia/Kathmandu`; D2 `CDR_ACTIVE_MSISDN_RULE`; D3 `D3_TOWER_PROFILE` |
| optional `CDR_DB_SSLMODE` | default `prefer` (D1 `DB_SSLMODE`, libpq `sslmode` for the others) |
| optional `CDR_DB_NAME` | the one database all three services live in; default `POSTGRES_DB`, else `casesdb`. `CDR_DB_NAME_D1`, `_AUDIT`, `_D3` override one service |
| optional `CDR_DB_SCHEMA_D1`, `CDR_DB_SCHEMA_AUDIT`, `CDR_DB_SCHEMA_D3` | schema of each service in that database; default `cdr_d1`, `cdr_audit`, `cdr_d3` (D1's views: `cdr_contract`). See `docs/SINGLE_DATABASE.md` |
| optional `CDR_DB_WAIT_SECONDS` | how long `provision.py` waits for the database to accept connections (default 60) |

Key derivation: `derive(label) = hmac.new(CDR_SECRET.encode(), label.encode(), sha256).hexdigest()`.

| Label | Used for |
|---|---|
| `pw:<role>` | password of each login role (`pw:cdr_it_migrator`, `pw:cdr_it_reader`, `pw:cdr_it_d2`, `pw:cdr_it_audit_w`, `pw:cdr_it_audit_r`, `pw:d3_owner`, `pw:d3_app`) |
| `d1-jwt` | D1 JWT HS256 key. Fixed: issuer `cdr-it-session`, audience `cdr-import-it`, claims `sub`, `case_ids` (list), `roles` (list) |
| `internal` | value of the `x-it-internal` header of the D3 token endpoint |
| `d3-keyring` | **not used** (the D3 dev key ring is a random file in `CDR_DATA_DIR`, see below) |

## Credentials the host injects

* **D1**: no credential is injected any more; it runs inside the main application. Its caller is the analyst of the CDR session
  with that session's one case and no roles (what the old token said), put in `request.state.cdr_claims` by `CdrSessionMiddleware`.
* **D2** (`http://127.0.0.1:$CDR_D2_PORT`): header `X-Analyst-Id: <analyst>` (`AUTH_MODE=development`). D2 does
  **not** check case access (`DEV_ALLOWED_CASES` empty = all cases): the host proxy must.
* **D3** (`http://127.0.0.1:$CDR_D3_PORT/api/cdr/...`): `Authorization: Bearer <SAMPLE token>` obtained from the
  loopback token endpoint (the browser never sees it):

  ```
  POST http://127.0.0.1:$CDR_D3_TOKEN_PORT/__it/token
  x-it-internal: derive('internal')
  {"user": "<username>", "case": "<case id>", "role": "analyst|importer|releaser|viewer"}
  -> {"token": "..."}      (400 bad body / unknown role, 403 wrong key or non-loopback caller)
  ```
  The token lives 30 minutes (D3 default). Request one per (user, case, role); caching ~5 minutes is fine - tokens
  and their registrations survive a restart of the D3 process.

### D3 dynamic access (`d3/cdr_support/dynamic_access.py`)

* Subject = `SAMPLE-D3-v1-user-it-<readable user, max 24 chars>.<sha256([user, case, role])[:16]>`: starts with the
  required prefix, matches D3's `SUBJECT_ID_PATTERN` (<= 64 chars), keeps the user readable in D3 audit rows and is
  injective up to a 64-bit hash collision. Subject -> (role, case) is registered in a thread-safe dict, mirrored to
  `CDR_DATA_DIR/d3-subjects.jsonl` (no credentials in it) so a restart does not lose it.
* Operations: `analyst` = the `OPS` list of `serve_d3.py`; `viewer` = only those ending in `.read`;
  `importer` = analyst + `cdr.d3.tower.import`; `releaser` = analyst + `cdr.d3.upload.review` + `cdr.d3.tower.verify`
  (nobody holds both; D3 additionally enforces that uploader and releaser differ).
* Case access: `view, analyse, export, verify` **on the one registered case only**. Unregistered subjects and every
  other case id are denied - also on resource-based routes (`/evidence/{id}/...`, report content), because D3
  resolves the stored case of the resource and asks `check_case` with it.
* Not case-bound in D3 (so not per-case here either): the **tower master data** (`/towers/*`) is global to the D3
  database. Every role may read it; import / release is only possible for `importer` / `releaser` tokens, whose
  case in the token is irrelevant for those routes. The host should only hand out those two roles to people allowed
  to change the shared tower list.

## Database provisioning - `python backend/cdr/runner/provision.py`

Only `psycopg` (v3) with the superuser; no `psql` / `pg_restore`. Exit code 0 = success, 1 = failure (message on
stderr), 2 = missing/invalid environment. One status line per step. Safe to run at every container start
(second run is a no-op apart from re-syncing role passwords). Order and reasons:

1. **roles** - reference-stack roles. Logins: `cdr_it_migrator` (owns D1 DB; D1 runtime + alembic login as in the
   reference), `cdr_it_reader` (D3 reads D1 views), `cdr_it_d2` (D2 reads D1 view), `cdr_it_audit_w` (D2 writes audit),
   `cdr_it_audit_r` (D3 reads audit), `d3_owner` (D3 migrations), `d3_app` (D3 runtime). Group role (NOLOGIN)
   `cdr_contract_reader`, granted to `cdr_it_d2` and `cdr_it_reader`. Created if missing, otherwise
   `ALTER ROLE ... PASSWORD` to keep them in sync with `CDR_SECRET`. The two reference superusers
   (`cdr_it_admin`, `cdr_it_d3super`) are not created: `CDR_DB_ADMIN_USER` replaces them.
2. **database** - the one database (normally `casesdb`) must exist; it is never created here and `PUBLIC`'s `CONNECT`
   is left alone (the case application and IPDR use it too). Explicit `CONNECT` grants for the CDR logins. Each
   service gets its own schema (steps 3 to 5) and a per-role `search_path`, so its SQL names no schema.
3. **d1** - `alembic upgrade head` (D1 migrations, head `f3b8a1c6d7e2`) as `cdr_it_migrator`. Alembic is the source
   of truth: it creates tables, append-only triggers and the three `cdr_contract` views, and (because the role exists
   already) their grants to `cdr_contract_reader`. Then the effect of `scripts/db/contract_reader_*.sql` is repeated
   idempotently. A database restored from the reference dump is already at head, so this is a no-op there; a fresh
   database writes `alembic_version` itself, so the dump's version rows are not needed.
4. **audit** - `d2/database/shared_audit/001_audit_events.sql`, `002_number_label_events.sql` (idempotent) with the
   psql variable `:"writer"` = `cdr_it_audit_w`, plus `SELECT` for `cdr_it_audit_r` (as in the dump).
5. **d3** - checks PostGIS is available (otherwise **fails** with a message naming the missing package), then
   `CREATE EXTENSION postgis` and `btree_gist` (schema `public`; D3's migration 0004 then finds `btree_gist` and needs
   no `CREATE` privilege on the shared database), schema `cdr_d3`
   (owner `d3_owner`), `GRANT USAGE` to `d3_app`, `ALTER ROLE d3_app/d3_owner IN DATABASE ... SET search_path =
   cdr_d3, public` (what `infra/postgres/init/01-schemas-and-roles.sh` did), then D3 `alembic upgrade head`
   (`migrations/cdr_d3`, head `0008_tower_india_admin`) as `d3_owner`; the migrations create every table, trigger and
   `d3_app` grant.
6. **d2** - nothing. In `CDR_SOURCE=c01_view` mode D2 owns no tables (reads D1's view, writes the audit DB);
   `d2/database/schema.sql` and `migrations/*.sql` are the legacy `legacy_table` mode and would clash with D1's
   `cdr_records` (DATABASE_CONFLICTS DB-01), so they are shipped for reference but **never applied**.

The result was compared with the reference dumps (`pg_dump -s` of the new databases vs `pg_restore -s` of the
`D:\CDR_Analysis_Backups\docker-to-local-2026-11-18` dumps): identical tables, constraints, triggers, functions,
views, grants and owners, except the intentionally omitted `d3_dev` schema (DEV sample data), the test table
`s6b_unrelated` of the audit dump, and a different `ARRAY[...]` deparse of CHECK constraints by PostgreSQL 16.14.
No dump-derived `*_schema.sql` / `roles.sql` files are shipped: the dumps were read, and everything in them is
reproduced by the migrations + the role/grant statements in `provision.py` (verified by the comparison above), so there
is a single source of truth that picks up future migrations.
No demo or test rows are inserted; there are no lookup/reference tables beyond `alembic_version`.
`cdr.test_database_guard` (ALTER DATABASE setting of the reference DB) is read only by D1's `tests/db_guard.py`
(test tooling), by no application code path, so it is **not** set.

## Run / test locally

```
python -m venv venv && venv/Scripts/pip install -r backend/cdr/requirements.txt      # Python 3.12
export CDR_DB_HOST=127.0.0.1 CDR_DB_PORT=5432 CDR_DB_ADMIN_USER=postgres CDR_DB_ADMIN_PASSWORD=...  # PostGIS-enabled Postgres
export CDR_SECRET=<long random> CDR_DATA_DIR=/var/lib/cdr
export CDR_D2_PORT=8102 CDR_D3_PORT=8103 CDR_D3_TOKEN_PORT=8104 CDR_PROFILE=india
python backend/cdr/runner/provision.py        # also runs the import schema's migrations (backend/cdr_alembic/import)
python backend/cdr/runner/run_d2.py &  python backend/cdr/runner/run_d3.py &    # D1 is part of the main application
# runner/smoke.py is obsolete (it drove D1 as a service); see backend/tests/test_cdr_import_inprocess.py
```
Health routes: D1 `GET /docs` or `/health`, D2 `GET /health`, D3 `GET /api/cdr/d3/health`. API routes keep the paths
of the originals (D1 `/imports`, `/source-files`, `/auth/me`, ... ; D2 `/api/cdr/...`; D3 `/api/cdr/...`), so the host
proxy only has to route by prefix/session. `runner/smoke.py` takes `--cdr-file`, `--towers-file` (defaults point at
`D:/CDR_Analysis/test-data`), `--case`.

## Changes to vendored code

**None inside `d1/app`, `d2/app`, `d3/app`, the migrations or the SQL files** (no `CDR-HOST:` patches were needed).
What differs from the originals, all outside the application code:
* `d1/` (now moved): its code went to `backend/app/cdr` with every `app.` import rewritten to `app.cdr.` (173 references),
  its migrations to `backend/cdr_alembic/import`, its SQL scripts to `backend/cdr_alembic/import/sql`, its ASN.1 profiles to
  `backend/app/cdr/asn1_profiles`. Behaviour changes, deliberately small: auth mode `session` (the caller comes from the CDR
  session instead of a JWT), settings built from the main settings (variables `CDR_D1_*`, no unprefixed `DB_*`), upload
  size/auth middleware read the CDR session cookie, no global `tempfile.tempdir`.
* `d2/`: `app/` and `database/`; no `scripts/`, `tests*`, `data/`. D2's `.env` loading finds no file (config is env only).
* `d3/`: `app/`, `migrations/cdr_d3`, `alembic.ini`; `dev_only/` trimmed to what the runtime imports
  (`__init__`, `adapters/`, `db.py`, `sample_data.py`, `fixtures/security_sample.json`; the 12 MB synthetic sample data,
  generators and demo scripts are dropped; the `d3_dev` migration branch is dropped). The adapters that read sample
  fixtures (`cdr_source`, `event_query`, `finding_source`, `evidence_source`) are not configured and never touch them.
* New: `d3/cdr_support/helpers.py` (verbatim copies of `tests/helpers.py::make_settings` and
  `tests/integration/test_upload_intake.py::make_policy`), `d3/cdr_support/dynamic_access.py` (subclasses of D3's
  DEV-ONLY policy / case-access adapters), `runner/*`, this README, `requirements.txt`.
* `run_d3.py` signs tokens with an identity provider built on the **persisted** key ring (the reference used the
  per-process one) and passes `auditor` through from the original `SecurityServices`; `tests.db_guard` is not used.

## Dependency notes (`requirements.txt`)

Union of the three requirement sets, test-only packages dropped. Conflicts: `sqlalchemy` D1 2.1.8 vs D3 2.0.57
(D3 pyproject: `<2.1`) -> **2.0.57**; `click` 8.5.0/8.5.1 -> 8.5.1; `PyJWT` D1 2.10.1 -> **2.15.1** because the host
app needs `>=2.15.1` in the same environment. Verified: `pip check` clean, D1 unit tests 580 passed and D2 unit tests
350 passed on this set, and the whole smoke run. `uvloop` is skipped on Windows.

## Behaviour notes / limitations

* D3 uses D3's DEV-ONLY sample identity/policy/key/scanner adapters (the only ones that exist; production adapters are
  PROPOSED contracts) with `D3_ENVIRONMENT=test` semantics exactly like the reference stack. Do not expose the sidecar
  ports outside loopback.
* D3 key ring `CDR_DATA_DIR/d3-dev-keyring.json` is created on first start and reused. Back it up with `d3-store/`:
  losing it makes stored reports/files unreadable (`integrity_check_failed`).
* The D3 `viewer` role cannot call `indicator.run` or `evidence.verify` (they are POST/non-read operations).
* D1 runs as the DB owner role (as in the reference stack), not as a restricted app role.
* Several sidecar processes may call `provision.py` concurrently only if started one after another; there is no
  cross-process lock (alembic and the SQL are idempotent, so a rare overlap fails and succeeds on retry).
