/** CDR-HOST: the app is served under a URL prefix (Vite `base`, e.g. "/cdr-ui/") inside the host application.
 * BASE_PATH is that prefix without the trailing slash ("" when served at the site root, which keeps the old behaviour).
 * Use it for router `basename` and for every plain <a href> / location.assign that points at an absolute app path. */
export const BASE_PATH: string = (import.meta.env.BASE_URL ?? "/").replace(/\/+$/, "");

/** Prefix an absolute in-app path ("/search") with the base ("/cdr-ui/search"). */
export function withBase(path: string): string {
  return BASE_PATH + path;
}
