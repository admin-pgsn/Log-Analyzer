# CDR Analysis screens (one application)

The CDR Analysis screens are one Vite/React page of the frontend project: code in the `cdr-*` folders of `frontend/src`, page `frontend/cdr.html`, built by
`frontend/vite.cdr.config.ts` and served by the host application under `/cdr-ui/`. They share the project's `package.json`, install and
test run with the main Knight Hawk app, but are built and shown separately (the main app embeds them in a frame), so neither app's styles
or security policy touch the other. The CDR screens used to
be three applications (`d1` import, `d2` search & analytics, `d3` location & reports) with three builds, three dependency sets and three
global stylesheets; they are now three **modules** of one app. Every address, every API path and every screen is the same as before.

The build output is committed in `frontend/cdr-dist/` (one `index.html`, `assets/`, and the shell files). The backend serves it
(`backend/app/api/cdr_ui.py`): any page address that is not a file gets `index.html`, and the app routes it.

## Layout

The CDR code is spread over the same folders as the main app, by kind of file; every CDR folder is named `cdr-<module>` (`cdr-import`,
`cdr-search`, `cdr-location`), so a CDR file is recognisable by its path and one pattern, `src/**/cdr-*/**`, selects all of it (type-check,
tests, lint and the main app's own configuration all use that pattern).

```
frontend/
  cdr.html                 page template of the CDR screens (loads the shared shell: header, sections, tabs); built as dist-cdr/index.html
  vite.cdr.config.ts       the CDR build (base /cdr-ui/, module CSS scoping, own PostCSS settings, manifest for the bundle guard)
  tsconfig.cdr.json        the CDR type-check (strict; separate from the main app's tsconfig.app.json)
  public-cdr/              cdr-workspace-shell.js|css  (the shared shell; one copy)
  env-cdr/                 .env.production (the host build's settings), .env.development; read only by the CDR build
  scripts/                 css-scope.ts (build step, see below), check-bundle.mjs (bundle guard), build-cdr.mjs (the host build)
  src/
    app/cdr-shell/         main.tsx (BrowserRouter, basename /cdr-ui), CdrApp.tsx (picks the module by the address, lazy-loaded, and marks
                           the page with it: data-cdr-module on <html> and <body>), owner.ts (the address rule, the same as the backend's
                           former page_owner and the shell's), env.d.ts (the build-time variables)
    app/cdr-<module>/      the module's shell: Module.tsx (what CdrApp loads: its stylesheet and start-up), App.tsx / routes / session
    pages/cdr-<module>/    the module's screens (location: its "screens")
    components/cdr-<module>/   its components (location: also components/cdr-location/map)
    layouts/cdr-import/    the import screens' layout
    api/cdr-<module>/      its API client (import: the former "services")
    auth/cdr-location/     the location screens' session handling
    hooks/ state/ lib/ types/ demo/ dev-only/   the module's hooks, state (search: its "context"), helpers, types, demo data, development-only code
    styles/cdr-<module>/   its global stylesheet (scoped, see below)
    test/cdr-<module>/     its tests (location's app tests sit beside the app code); test/cdr-shared/setup.ts is the CDR tests' set-up
                           (the main app's is test/setup.ts)

Modules and their addresses:  cdr-import (was d1: upload, mapping, history, evidence)  /upload, /import/*, /imports/*
                              cdr-search (was d2: search, graph, frequency, contacts ...)  everything else, including /
                              cdr-location (was d3: map, towers, timeline, reports ...)  /cases/*, /towers/*
```

Each module keeps its own components, state, API client, types and tests unchanged. A module's `app/cdr-<module>/Module.tsx` is what `CdrApp` loads (it
imports the module's stylesheet and does its start-up: the search module loads its display profile, the location module its session).

## Why the stylesheets are conditioned on the module

Each module has a global stylesheet. Its rules style the *whole page*, including the shared shell's header and tabs (`*`, `button`,
`body` fonts, `body:has(#cdr-ws-ctx) .breadcrumbs`, ...). In one bundle the three would collide. `scripts/css-scope.ts` (a PostCSS plugin,
see `vite.cdr.config.ts`) therefore conditions every rule of a stylesheet under `src/styles/cdr-<name>/` on the module on screen:

```
body:has(#x) .y   ->   body:where([data-cdr-module="import"]):has(#x) .y      (root-like selectors keep their element)
.btn              ->   :where(body[data-cdr-module="import"]) .btn            (everything else: below a body that carries the mark)
```

`CdrApp` sets the mark (before the first render, and again on every change of module). `:where()` adds no specificity, so the cascade
inside a module and against the shell's own stylesheet is exactly what it was; and there is no wrapper element, so the module's DOM is
what the original application rendered in `#root`. Third-party stylesheets (MapLibre, xyflow) and the shell's are not touched. Do not write
page-level rules outside a module's own stylesheet.

## Build, test, develop

Node 22 (router 8 and jsdom 30 ask for >= 22.22; the Docker image uses Node 24). One install for both apps, from `frontend/`
(`.npmrc` blocks install scripts).

```
cd frontend
npm ci
npm run typecheck                          # tsc -b: the main app, its tooling and the CDR screens (tsconfig.cdr.json)
npm test                                   # vitest, two projects: "main" (the Knight Hawk app) and "cdr" (the cdr-* folders of src, and scripts/)
npx vitest run --project cdr               # only the CDR tests
npm run build:cdr                          # the production build into frontend/cdr-dist (what the backend serves and the Docker image copies):
                                           # type-check, build (base /cdr-ui/, host settings from env-cdr/.env.production), bundle guard, manifest removed
npx vite build --config vite.cdr.config.ts # the same build into dist-cdr/ for experiments; `npm run check:bundle` runs the guard on it
npm run preview:cdr                        # serves dist-cdr/ at http://127.0.0.1:4173/cdr-ui/ with /api proxied to the running host (port 9000)
npm run dev:cdr                            # http://127.0.0.1:5174/, /api proxied to VITE_DEV_PROXY_TARGET (default http://127.0.0.1:9000)
```

`npm run build` is the main app's build only (what the main Docker image runs); the CDR screens' result, `frontend/cdr-dist`, is committed.

The bundle guard (`scripts/check-bundle.mjs`, from the location screens' security checks) fails the build on: development-only code or the
mock session anywhere, `VITE_` strings, inline scripts or styles in the page, external URLs in the page or the stylesheets, non-image `data:`
URIs. The location module's own chunks (found through the build manifest) must also contain no `Authorization` or `Bearer`: the location
screens handle no credentials. The import and search modules legitimately do (the import module's optional development token, the search
module's HTTP library), so those two rules are not applied to their chunks.

Build-time settings (`.env.production`, no secrets): `VITE_API_BASE_URL=/api/cdr/proxy/d1` (import), `VITE_CDR_PROXY=1` (search and
location calls go through the host's same-origin paths), `VITE_D3_ORIGIN=/cdr-ui`, and the location module's `VITE_D3_TOWER_PROFILE=india`,
`VITE_D3_DEMO_MAP=india`, `VITE_D3_OPEN_MAP=on`, `VITE_D3_OSM_DEFAULT=on`. The search module's own API base is `VITE_SEARCH_API_BASE_URL`
(it used to share the name `VITE_API_BASE_URL` with the import module).

## Contract with the host

* Served at `/cdr-ui/` on the host origin; the host (`backend/app/api/cdr_ui.py`) sends the CSP, framing and cache headers.
* Browser API paths (relative, same origin; unchanged):
  * import: `/api/cdr/proxy/d1/<p>`
  * search & analytics: `/api/cdr/proxy/d2/<p>` and `/api/cdr/proxy/d2-root/{health,api/profile}`
  * location & reports: `/api/cdr/cases/{case}/...`, `/api/cdr/d3/...`, `/api/cdr/towers...`, `/api/cdr/evidence...`, plus
    `/api/cdr/proxy/d2/analytics/top-contacts` (number suggestions) and `/api/cdr/proxy/d1/source-files/{id}/custody-events|verify-integrity`
  * shell: `GET /api/cdr/shell/session` and `GET /api/cdr/proxy/d1/imports?limit=200` (the count badge of "Import history").
* Case context: the import and search modules read the cookie `cdr_it_case` (set readable, not HttpOnly, by the host when it opens the session).
* The shell's "Sign out" (only when the session JSON says `auto: false`) posts `{type: 'CDR_EXIT'}` to the parent window; case switching is the host's.

## Notes for the host (CSP / serving)

* MapLibre loads the OpenStreetMap raster tiles with `fetch()`, which `connect-src` governs, not `img-src`: the host CSP needs
  `connect-src 'self' https://tile.openstreetmap.org` (and `img-src ... https://tile.openstreetmap.org`); `cdr_ui.py` sets both. Without it the map
  falls back to the offline background.
* The MapLibre worker is `/cdr-ui/assets/maplibre-gl-worker-<hash>.mjs`, started through a `blob:` module worker (`worker-src 'self' blob:`,
  `script-src 'self'`; no inline script, no eval). `.mjs` must be served as `text/javascript` (`cdr_ui.py` does).

## What changed from the three applications

Nothing user-visible. Source changes (all small, marked `CDR-HOST:` where they were host adaptations before):

* one `package.json`, one lock file and one install, shared with the main app (React 19, react-router 8, TypeScript 7, Vite 8, Vitest 5);
  the CDR build keeps its own Vite configuration, type-check configuration and test project;
* one router and one entry (`main.tsx`, `CdrApp.tsx`) instead of three; a module's old `main.tsx` is now its `Module.tsx`;
* module stylesheets conditioned on the module on screen (above); the shell script works out which module a page belongs to from its
  address (meta `cdr-app="cdr"`);
* the search module's API base variable renamed (above); one test setup file; a single build with `lucide-react` 1.x for all modules;
* dropped, because they only served a standalone D3 or its original monorepo: the dev-proxy and dev-auth scripts, the live end-to-end
  script, the nginx-header and monorepo-shell tests, and `check:csp` (it read the original monorepo's nginx file; the real policy is the
  one the backend sends, `backend/app/api/cdr_ui.py`, and a violation shows up as a browser console error).

How it was checked: all 14 screens (import, search, location) were screenshotted through the running host before and after and compared pixel
by pixel (13 identical to within 0.05%; the call graph differs by the same 1.3% the old build differs from itself between runs), with zero
browser errors, plus in-browser tests of switching module without a reload, in-module router navigation and plain links.
