// Which module shows a page. The same rule as the host's (backend/app/api/cdr_ui.py `page_owner`): the addresses of the three former
// applications did not overlap, so every existing address keeps working.
export type ModuleName = "import" | "search" | "location";

const IMPORT_PAGES = /^\/(upload|import|imports)(\/|$)/;
const LOCATION_PAGES = /^\/(cases|towers)(\/|$)/;

export function pageOwner(pathname: string): ModuleName {
  if (IMPORT_PAGES.test(pathname)) return "import";
  if (LOCATION_PAGES.test(pathname)) return "location";
  return "search";
}
