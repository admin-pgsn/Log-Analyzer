/// <reference types="vite/client" />

interface ImportMetaEnv {
  readonly VITE_API_BASE_URL?: string
  readonly VITE_DEV_ANALYST_ID?: string
  // CDR-HOST: "1" when built for the host application (calls go through its same-origin proxy)
  readonly VITE_CDR_PROXY?: string
  readonly VITE_D3_ORIGIN?: string
}

interface ImportMeta {
  readonly env: ImportMetaEnv
}
