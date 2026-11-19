# Developer 1 Frontend: CDR Import UI

React 18 + TypeScript + Vite. Six screens for CDR upload, import settings, field mapping and validation preview, import progress, history and details, and row-level validation errors.

```powershell
cd frontend
npm install
npm run dev      # http://localhost:5173
npm test         # vitest
npm run build    # type-check + production build to dist/
```

## Structure
| Path | Purpose |
|---|---|
| `src/layout/AppLayout.tsx` | Navy sidebar (Developer 1 navigation only), top bar with case selector and analyst area |
| `src/components/ui.tsx` | Shared cards, stat cards, badges, progress bars, stepper, filters, pagination, notices |
| `src/pages/*` | The six screens; import details lives at `/imports/:id` |
| `src/state/AppState.tsx` | Selected case and the import draft (files, settings, mapping) shared across the wizard |
| `src/services/importsService.ts` | **The only data source used by pages.** Always the backend API; demo data only when `VITE_DEMO_MODE=true` |
| `src/services/apiClient.ts` | Base URL, bearer token and error handling for backend calls |
| `src/demo/demoData.ts` | **Demonstration data only.** Synthetic `DEMO-*` values; never shown without the "Demonstration data" banner |
| `src/types/api.ts` | Types mirroring the backend response schemas |
| `src/utils/previewValidation.ts` | Client-side preview checks mirroring the backend's normalization rules |

## Routes
`/upload` · `/import/settings` · `/import/mapping` · `/imports` · `/imports/:id` · `/imports/:id/progress` · `/imports/:id/errors`

## Backend integration
The frontend always uses the real backend. `frontend/.env.development` (committed) points at `http://localhost:8000`; override it in `frontend/.env.local`:
- `VITE_API_BASE_URL`: backend URL, including `API_PREFIX` if one is set. Blank = same origin. Development default `/api`: the dev server forwards it to `VITE_DEV_PROXY_TARGET` (default `http://localhost:8000`).
- `VITE_DEMO_MODE=true`: synthetic demo data for UI work and tests only. It is never active unless set, and production builds contain no demo data.
- `VITE_API_TOKEN`: development-only bearer token. Generate it with `python backend/scripts/dev/dev_token.py`, which writes `.env.development.local` (git-ignored, never loaded by production builds). Leave it blank if the backend runs with `AUTH_MODE=disabled`. Never use a production token.

With the `/api` proxy no backend CORS entry is needed. A direct `VITE_API_BASE_URL=http://localhost:8000` needs `CORS_ALLOWED_ORIGINS=http://localhost:5173`.

**Connected:**
- `GET /auth/me`: analyst name and case list. Free case entry when the token grants all cases.
- `GET /meta/import-options`: upload limits and contract fields.
- `POST /imports`: single and bulk upload.
- `POST /imports/{id}/process`: field mapping, delimiter, encoding, sheet.
- `GET /imports/{id}`: progress and results, polled while processing; Refresh, Start processing and Retry failed files.
- History, details and errors read the same API (`GET /imports`, `/imports/{id}/errors`).
- The sidebar's Progress and Errors links open the newest import of the selected case (`/imports/latest/...`).

**Also connected (D1 completion):**
- Wizard operator (`POST /imports` `operator`), format override (`format`), timezone and date range with mode (ProcessRequest).
- Mapping screen uses the backend preview (`POST /imports/preview`) for CSV/XLS/XLSX/XML, with row-level errors and warnings. Unmapped fields are sent as `null`, so name fallback never overrides them.
- History shows and filters by operator.
- Errors export uses the server CSV (`/imports/{id}/errors/export`).
- Demo mode keeps a local preview.
- ASN.1 files need an ASN.1 profile, selected in the wizard (list from `/meta/import-options`); IPDR/XML needs no extra option.

**Safe end-to-end testing:** `python backend/scripts/dev/rollback_server.py --port 8001` runs the real API with every database change rolled back on exit and evidence kept in a temporary folder.
