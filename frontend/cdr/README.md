# CDR frontends (D1 / D2 / D3) - sources patched for the host application

The three Vite/React frontends of the CDR Analysis module are served by the host application from the URL prefix
`/cdr-ui/` on the host origin, and every backend call goes through the host's same-origin proxy (cookie `cdr_session`,
no tokens in the browser). The sources in `d1`, `d2`, `d3` are copies of the original frontends with the changes listed
below. Every change is marked with the comment `CDR-HOST:` (`grep -rn "CDR-HOST" d1 d2 d3`). Behaviour at Vite base `/`
(site root, no `VITE_CDR_PROXY`) is unchanged, so the existing vitest suites still pass.

The built bundles are in `backend/frontend/cdr-dist/{d1,d2,d3}` (committed build output of the commands below).

## Rebuild

Node 22 (D3 needs >= 22.13). In each directory run `npm ci` once, then:

```
# d1  (React + TS, Vite 5)
cd d1 && npm ci
VITE_API_BASE_URL=/api/cdr/proxy/d1  node node_modules/vite/bin/vite.js build --base /cdr-ui/ --outDir ../../../backend/frontend/cdr-dist/d1 --emptyOutDir

# d2  (React + TypeScript, axios, Vite 5; converted from JavaScript, strict mode)
cd d2 && npm ci
npm run typecheck   # tsc --noEmit
node node_modules/vitest/vitest.mjs run   # 87 tests
VITE_CDR_PROXY=1 VITE_D3_ORIGIN=/cdr-ui  node node_modules/vite/bin/vite.js build --base /cdr-ui/ --outDir ../../../backend/frontend/cdr-dist/d2 --emptyOutDir

# d3  (React + TS, Vite 8, own router, MapLibre)
cd d3 && npm ci
VITE_D3_TOWER_PROFILE=india VITE_D3_DEMO_MAP=india VITE_D3_OPEN_MAP=on VITE_D3_OSM_DEFAULT=on VITE_CDR_PROXY=1 \
  node node_modules/vite/bin/vite.js build --base /cdr-ui/ --outDir ../../../backend/frontend/cdr-dist/d3 --emptyOutDir
```

(paths in `--outDir` are relative to `frontend/cdr/<app>`; on Windows Git Bash prefix the command with
`MSYS_NO_PATHCONV=1`, otherwise `--base /cdr-ui/` is rewritten to a Git path.)
Tests: `npx vitest run` in each directory; typecheck: `npx tsc -b` (d1), `npx tsc --noEmit` (d3). The d3 test
`scripts/nginx-headers.test.mjs` needs the original monorepo (`infra/nginx/snippets/security-headers.conf`) and fails
outside it; `scripts/workspace-shell.test.mjs` is skipped outside it (it compares the shell with the monorepo master copy,
which is the un-patched dev variant).

## Contract with the host

* Every bundle is built with `base: '/cdr-ui/'`; `/cdr-ui/assets/**` is looked up in d1, d2, d3 in turn (hashed names differ).
  index.html by page owner (path after `/cdr-ui`): d1 `/upload`, `/import/**`, `/imports/**`; d3 `/cases/**`, `/towers`;
  d2 everything else. `/cdr-ui/cdr-workspace-shell.js|css` (identical in all three) are in the dist root.
* Browser API paths (relative, same origin):
  * D1: `/api/cdr/proxy/d1/<p>` (host -> D1 backend `/<p>`), e.g. `/api/cdr/proxy/d1/imports`.
  * D2: `/api/cdr/proxy/d2/<p>` (host -> D2 `/api/cdr/<p>`) and `/api/cdr/proxy/d2-root/<p>` (host -> D2 `/<p>`; used for `/health`
    and `/api/profile`, i.e. `/api/cdr/proxy/d2-root/health`, `/api/cdr/proxy/d2-root/api/profile`).
  * D3: native `/api/cdr/cases/{case}/...`, `/api/cdr/d3/...`, `/api/cdr/towers...`, `/api/cdr/evidence...`, plus (host build only)
    `/api/cdr/proxy/d2/analytics/top-contacts?...` (number suggestions) and
    `/api/cdr/proxy/d1/source-files/{id}/custody-events|verify-integrity` (imported-file integrity check).
  * Shell: `GET /api/cdr/shell/session` (JSON `{user, cases[], case, profile{msisdn,timezone,d3_tower_profile,map_mode}, auto:true}`;
    401 shows "Session expired - reopen CDR Analysis from the main menu"), and `GET /api/cdr/proxy/d1/imports?limit=200`
    (count badge on "Import history").
* Case context: D1/D2 `utils/sharedCase.*` still read the cookie `cdr_it_case`. The host must set a readable (not HttpOnly)
  cookie `cdr_it_case=<case_id>; path=/` when it creates the session. Not changed in the sources on purpose.
* The shell's "Sign out" (only rendered when the session JSON has `auto: false`) does
  `window.parent.postMessage({type: 'CDR_EXIT'}, location.origin)`; case switching is host-owned (read-only case label).

## What was patched

d1 (`CDR-Analysis-Developer1/frontend`)
* `src/utils/basePath.ts` (new): `BASE_PATH` from `import.meta.env.BASE_URL`, `withBase()`.
* `src/main.tsx`: `<BrowserRouter basename>` = base without trailing slash.
* `src/pages/ImportProgressPage.tsx`: two plain `<a href>` ("Search this case's records" -> `/search` of d2, "Verify the evidence files" -> `/cases/.../evidence` of d3) get the base prefix.
* No API change: `VITE_API_BASE_URL=/api/cdr/proxy/d1` at build time.

d2 (`CDR_Investigation_System/frontend`)
* `src/utils/basePath.js` (new), `src/main.jsx`: router `basename`.
* `src/api/client.js`: with `VITE_CDR_PROXY=1` a request interceptor rewrites every axios url (`proxyUrl()`; all D2 calls, including
  CSV export and report download, use this axios instance; there is no fetch/EventSource/window.open) and does not send `X-Analyst-Id`.
* `src/test/hostProxy.test.js` (new): unit test of the rewrite.
* `VITE_D3_ORIGIN=/cdr-ui` makes the "Geographic search" link `/cdr-ui/cases/<case>/geo-search`.

d3 (`d3-location-investigation/frontend`)
* `src/app/routes.ts`: `BASE_PATH`, `appPath()`, `stripBase()`; `casePath()` is prefixed. `src/main.tsx` passes the pathname with the base removed to the router.
* `src/app/AppShell.tsx`, `src/components/Notices.tsx`, `src/screens/HomeScreen.tsx`: hard-coded `/`, `/towers` links use `appPath()`.
* `src/api/client.ts` (`d1Api()`, `d2Api()`), `src/components/activeNumbers.ts`, `src/components/integrity.ts`: the only two call sites
  outside the native D3 prefixes are redirected to the host's D1/D2 proxy when `VITE_CDR_PROXY=1`.
* `src/app/hostBase.test.ts` (new).
* Map: worker is a Vite `?url` asset (base-aware), the offline style has no URLs, the OSM raster tiles are
  `https://tile.openstreetmap.org/{z}/{x}/{y}.png` (see CSP note in the delivery report).

shell (`public/cdr-workspace-shell.js|css`, identical copy in d1, d2, d3; master copy of the dev variant is in the original monorepo)
* `BASE = "/cdr-ui"` constant at the top; `ORIGIN` = `{d1,d2,d3,session: BASE}`; route matching on `appPath()` (pathname without BASE).
* `/cdr-workspace.config.json` fetch and `/__cdr_it/*` calls removed; session from `GET /api/cdr/shell/session`; 401 -> "Session expired" message;
  no "Sign in" link; read-only case label (`.case-ro` in the css); import badge from `/api/cdr/proxy/d1/imports?limit=200`.
* To serve under another prefix change `BASE` in the shell and rebuild with the matching `--base`.

## Notes for the host (CSP / serving)

* MapLibre (D3 map, built with `VITE_D3_OSM_DEFAULT=on`) loads the OpenStreetMap raster tiles with `fetch()`, which is governed by
  `connect-src`, not `img-src`. With `connect-src 'self'` every tile request is blocked (verified in headless Edge: the map then shows only the
  grey background). To show the real map the host CSP needs `connect-src 'self' https://tile.openstreetmap.org` (keep `img-src ... https://tile.openstreetmap.org`).
  Without it the map degrades to the offline background; everything else works.
* The MapLibre worker is `/cdr-ui/assets/maplibre-gl-worker-<hash>.mjs`, started through a `blob:` module worker that imports it
  (`worker-src 'self' blob:` and `script-src 'self'` are sufficient; no inline script, no eval). Serve `.mjs` as `text/javascript`.
* d2 and d3 have no `<link rel="icon">`, so the browser requests `/favicon.ico` at the origin root (d1 has an inline data: icon).
