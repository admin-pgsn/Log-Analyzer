/**
 * DEVELOPMENT-ONLY mock session (Phase 0 Step 9).
 *
 * Loaded only through `import.meta.env.DEV` (src/main.tsx), so it is not part of production
 * builds (verified by scripts/check-bundle.mjs). It holds NO token, credential or principal and
 * never calls the backend. The label states what is true in development: the Vite dev-server
 * proxy (P1-B2, scripts/dev-auth.mjs) adds the DEV credential to API requests; the browser
 * never holds it and does not know the principal.
 */
import type { AuthSession } from "../../auth/cdr-location/session";

export function createMockSession(): AuthSession {
  return Object.freeze({
    kind: "dev-mock",
    label: "DEVELOPMENT MODE – API requests are authenticated by the local development proxy. The browser does not hold the session credential.",
  });
}
