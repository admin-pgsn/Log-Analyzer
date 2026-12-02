# CDR Analysis inside the application (port 9000)

CDR Analysis is the sidebar entry **CDR Analysis**, directly above **IPDR Analysis**. The whole application, including both modules, is
served on one address: http://localhost:9000/.

## What is where

| Part | Where | Notes |
|---|---|---|
| Sidebar entry and page | `frontend/src/kh/pages/CDRPage.tsx`, `frontend/src/components/AppLayout.tsx`, `frontend/src/App.tsx` | Case chooser on top, the CDR workspace in a frame below (like IPDR). Route `/kh/cdr`. |
| CDR screens (one web app: import, search & analytics, location & reports) | `frontend/cdr-dist` (sources: the `cdr-*` folders of `frontend/src`, see `docs/CDR_FRONTEND.md`) | Served by the backend at `/cdr-ui/` (`app/api/cdr_ui.py`). One build with base `/cdr-ui/`; the app routes its pages in the browser. |
| Session | `app/api/cdr_session.py`, `app/cdr_host/session.py` | `GET /api/cdr/session?case_id=...` checks the user may open the case, then sets the HttpOnly cookie `cdr_session` (one user, one case). |
| CDR (3 parts) | `backend/app/cdr/` (import, search & analytics, location & reports), see `docs/CDR_BACKEND.md` | Run inside the backend, mounted at `/api/cdr/...` behind the session checks (`app/cdr/api/session_guard.py`). No process of their own, no ports. |
| CDR schemas | `cdr_d1` (+ `cdr_contract`), `cdr_audit`, `cdr_d3` in the main database (`casesdb`), see `docs/SINGLE_DATABASE.md` | Prepared at start by `backend/app/cdr/provisioning` (idempotent). `db/Dockerfile` adds PostGIS to the existing image. |

## Security model

* The CDR parts are part of the backend: Caddy only forwards `/api/cdr/*` and `/cdr-ui/*` to it, and every CDR request passes the session checks first.
* Every `/api/cdr/*` call needs a valid `cdr_session`. The browser's own `Authorization` / `X-Analyst-Id` headers are dropped and replaced by
  the credential built from the session (D1: none, it runs inside the backend and takes the analyst and the one case from the session; D2: none, it takes the analyst from the session too; D3: a token for the
  user, case and role).
* A case in the URL, query string or JSON body that differs from the open case is refused (403). Switching case opens a new session.
* A viewer can read but not change anything in D1/D2; in D3 the viewer's token carries read rights only. Tower lists follow the two-person
  rule: an investigator imports, a supervisor/administrator/super admin releases.
* No credential, key or service address is ever sent to the browser.

## Start-up (Docker)

```powershell
docker compose --profile app up -d --build
```

The first start of the backend prepares the CDR schemas (about a minute); the CDR page says "CDR Analysis is starting" until that has finished. Nothing has to be added to `.env`: all CDR passwords and keys derive from `JWT_SECRET` (or `CDR_SECRET`, see `.env.example`).

The database image now includes PostGIS (`db/Dockerfile`). It is the same PostgreSQL 17 and the same data volume, so existing data stays.

## Tests

* `backend/tests/test_cdr_import_inprocess.py`, `test_cdr_analytics_inprocess.py`, `test_cdr_location_inprocess.py`: the session rules in front of each part, who the caller is, settings, the location part's lazy build and token.
* `backend/tests/test_cdr_session.py`, `test_cdr_session_and_ui.py`, `test_cdr_case_access.py`: the session, the case access, `/cdr-ui`.

## Who sees which case (CDR and IPDR)

Both case choosers list only the cases the signed-in person may open (the same rule as "My cases"), and not closed or archived ones.
It is enforced on the server too: CDR opens a session only for such a case, and its in-screen case list shows only that case; the
IPDR token carries the allowed cases and every IPDR call outside them answers "not found".
Tests: `backend/tests/test_ipdr_case_scope.py`, `test_cdr_case_access.py`, `test_cdr_forwarding.py`.

## Deploying on a new computer (everything works from a clean start)

1. Copy the project folder including `backend/models/` (the search model, read offline) and `frontend/{ipdr-dist,cdr-dist}` (built screens).
2. `.env`: run `demo-setup.ps1` (it generates every secret), or copy `.env.example` and replace each `change-me` — IPDR needs its
   two passwords, `IPDR_JWT_SECRET` and `IPDR_EMBED_SECRET` (32+ characters); compose refuses to start without them.
3. `docker compose --profile app up -d --build`, then http://localhost:9000/. The first start (about two minutes) runs the migrations,
   creates the CDR databases and the one internal IPDR account the application opens IPDR with (`python -m app.ipdr.admin
   ensure-embed-user`, run by the backend's start command; it does nothing when an IPDR account exists).
4. Create the first login: `docker compose exec backend python -m scripts.create_user <name> --role admin --clearance confidential --password-stdin`.
   Without ollama on the host the case assistant is off; everything else works.

Verified on a clean machine-like start (new volumes, different port): pages, login, case creation, CDR session and the three CDR parts,
the case lists, IPDR token/list/overview, and a backup -> check -> restore -> same checks again.

## Backups

`docker compose --profile backup run --rm backup` now saves the whole database (cases, IPDR and CDR schemas, in one `database.dump`),
the uploads and Caddy's state; `restore.sh check <name>` proves all of them restorable and
`restore.sh apply <name>` replaces them (stop `backend worker web` first).
