/// <reference types="vite/client" />

interface ImportMetaEnv {
  /** Backend base URL including any API prefix, e.g. http://localhost:8000. Empty = same origin. */
  readonly VITE_API_BASE_URL?: string;
  /** Development only: bearer token sent with every request. Never put production tokens here. */
  readonly VITE_API_TOKEN?: string;
  /** "true" = synthetic demo data (UI development/tests only). Never set in production. */
  readonly VITE_DEMO_MODE?: string;
}

interface ImportMeta {
  readonly env: ImportMetaEnv;
}
