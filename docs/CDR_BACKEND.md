# CDR Analysis in the backend

CDR Analysis (call-record import, search and analytics, cell-tower location and court reports) is part of the main backend. It used
to be three separate backends started as processes of their own behind a forwarding proxy (folders `d1`, `d2`, `d3`); they are now
one package, `backend/app/cdr/`, organised by layer, and run inside the main application.

## Layout

```
backend/
  app/cdr/
    api/            routes/ (all routers), session_guard.py (the CDR session checks), errors.py, limits.py, middleware.py, deps.py
    core/           config.py (import), analytics_config.py + analytics_env.py (search), location_config.py (location),
                    location_host.py (location's runtime and token), location_runtime.py, deployment.py (shared facts)
    db/             base.py + session.py (import), connections.py + pooling.py + audit_store.py (search),
                    location_base.py + location_session.py (location)
    models/ schemas/ repositories/ services/ security/ reporting/ integrations/ importers/ intake/ storage/ outbox/ domain/ parsers/ utils/
    integrations/sample_adapters/   the DEV-ONLY adapters of the location part (identity, key ring, scanner, sample data)
    asn1_profiles/  decoding profiles for ASN.1 call-record files
    provisioning/   roles, schemas, migrations (run at every start): `python -m app.cdr.provisioning`
    main.py         create_import_app(), create_analytics_app(), create_location_app(), prepare(), shutdown()
  cdr_alembic/
    import/         migrations of the import tables and D1's views (schema cdr), with its SQL scripts
    location/       migrations of the location tables (schema cdr)
    audit/          SQL scripts of the audit store (schema cdr); legacy_search_table/ = old scripts that are never applied
```

The three parts keep their own names inside the code only where two files would clash (`analytics_config.py`, `location_config.py`,
`analyst_auth.py`, `location_base.py`, `styled_renderers.py`, `location_health.py`). They are three FastAPI applications, not three
routers of one, because each has its own error format that the screens depend on and the location part its own deny-by-default
route guard. Each is mounted by `app/main.py`:

| Part | Mounted at | Its own routes |
|---|---|---|
| Import (call records, evidence, cases) | `/api/cdr/proxy/d1` | `/imports`, `/source-files/...`, `/auth/me`, ... |
| Search & analytics (labels, reports, audit) | `/api/cdr/proxy/d2` | `/search`, `/analytics/...`, `/labels`, `/audit-events`, `/cases`, ... |
| Location & reports | `/api/cdr` (after the two above and the session routes) | `cases/<case>/...`, `d3/...`, `towers/...`, `evidence/...` |

The screens call these URLs unchanged. `/api/cdr/proxy/d2-root/health` and `/api/cdr/proxy/d2-root/api/profile` are answered by
`app/api/cdr_session.py`.

## Who may call, and for which case

Every CDR request first passes `CdrSessionMiddleware` (`app/cdr/api/session_guard.py`), before the request body is read (FastAPI saves
an upload before any later check could refuse it):

* a valid `cdr_session` cookie (`app/api/cdr_session.py`); the browser's own `Authorization` / `X-Analyst-Id` headers mean nothing;
* the case in the session is the only case a call may touch: a different case in the query string, at any depth of a JSON body, or in
  the URL of `cases/<case>/...` is refused with 403;
* a viewer may read, not change (import and search parts; the location part has its own token that carries the role);
* no path tricks (`..`, `\`, `%`, control characters).

After that, each part decides who the caller is from the session, without a token travelling between services:

* import: `AUTH_MODE=session`, the analyst of the session with its one case and no roles;
* search & analytics: `AUTH_MODE=session`, the analyst of the session (audit rows and the `X-Auth-Mode` header say `session`);
* location: the middleware mints the part's own token for (user, case, role) in-process (`location_host.gate`) and the part checks
  it with its own security services, exactly as before. The key ring (`d3-dev-keyring.json`), the subject registry
  (`d3-subjects.jsonl`) and the encrypted file store (`d3-store/`) are the same files in the CDR data folder, so earlier reports and
  files stay readable.

## Configuration

Each part's settings are built from the main application's settings (`CDR_SECRET`, `CDR_PROFILE`, `CDR_DB_*`, `POSTGRES_*`), never read
from the process environment: import `app/cdr/core/config.py`, search `app/cdr/core/analytics_config.py` (served by
`analytics_env.py`), location `app/cdr/core/location_host.py`. The facts they share (which database and schema, the TLS mode, the
login passwords) are in `app/cdr/core/deployment.py`. Optional overrides read from the main process: `CDR_DB_NAME`,
`CDR_DB_NAME_D1|AUDIT|D3`, `CDR_DB_SCHEMA_D1|AUDIT|D3`, `CDR_DB_SSLMODE`. The location part builds its runtime lazily, on the first
request that reaches it: importing the application creates no file and opens no connection.

Each part has a database login of its own with a per-role `search_path` (see SINGLE_DATABASE.md): `cdr_it_migrator` (import),
`cdr_it_reader` and `cdr_it_d2` (read the import part's views), `cdr_it_audit_w` / `cdr_it_audit_r` (write / read the audit store),
`d3_owner` / `d3_app` (location). Passwords are `HMAC-SHA256(CDR_SECRET, "pw:<role>")`.

## Provisioning and migrations

`python -m app.cdr.provisioning` (started in the background by `app/cdr_host/provisioner.py` at every start; idempotent) creates the
roles, schemas, extensions and grants and runs the two Alembic chains in child processes (`cdr_alembic/import`, `cdr_alembic/location`;
their settings are environment variables). The audit store's SQL is applied from `cdr_alembic/audit`.

## What changed from the three sidecars

Nothing was added to the features. Deliberate behaviour changes: identity from the session instead of an injected JWT, a header or a
token endpoint; settings from the main settings; audit rows say `session` instead of `development`; the case list of the search part
shows the open case only (the proxy used to filter it); no CORS (same origin); log redaction of 7+ digit runs applies to the CDR
loggers only (it used to be every logger of the location process); the SQLAlchemy version is the main environment's (2.1) instead of the
2.0.57 the import and location parts were pinned to; the location part's API prefix may be empty. The separate Python environment, the
launcher scripts, the loopback ports, the token endpoint and the forwarding proxy are gone.

Known gaps: the SAMPLE key ring and sample adapters of the location part are DEV-ONLY by design (the part cannot run in production mode
until real adapters exist); the MSISDN rules exist in two copies (`services/` and `utils/`); `reporting/` has two XLSX writers
(`renderers.py`, `styled_renderers.py`); three configuration modules instead of one.

## Tests

`backend/tests/test_cdr_import_inprocess.py`, `test_cdr_analytics_inprocess.py`, `test_cdr_location_inprocess.py` (session rules, the
caller, settings, the lazy build, the token), `test_cdr_session_and_ui.py`, `test_cdr_session.py`, `test_cdr_case_access.py`.
