/// <reference types="vite/client" />

interface ImportMetaEnv {
  // import module: backend base URL including any API prefix (the host's build sets /api/cdr/proxy/d1). Empty = same origin.
  readonly VITE_API_BASE_URL?: string;
  /** Development only: bearer token sent with every import request. Never put production tokens here. */
  readonly VITE_API_TOKEN?: string;
  /** "true" = synthetic demo data in the import screens (UI development/tests only). Never set in production. */
  readonly VITE_DEMO_MODE?: string;
  // search module: base URL of its API (empty = same origin)
  readonly VITE_SEARCH_API_BASE_URL?: string;
  readonly VITE_DEV_ANALYST_ID?: string;
  // search and location modules: "1" when built for the host application (calls go through its same-origin proxy paths)
  readonly VITE_CDR_PROXY?: string;
  readonly VITE_D3_ORIGIN?: string;
}

interface ImportMeta {
  readonly env: ImportMetaEnv;
}
