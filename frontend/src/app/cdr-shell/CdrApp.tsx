import { lazy, Suspense, useLayoutEffect } from "react";
import { useLocation } from "react-router";

import { type ModuleName, pageOwner } from "./owner";

// One module is loaded at a time: the map library of the location screens, the charts of the search screens and the import wizard
// each stay out of the bundle of the others.
const ImportModule = lazy(() => import("../cdr-import/Module"));
const SearchModule = lazy(() => import("../cdr-search/Module"));
const LocationModule = lazy(() => import("../cdr-location/Module"));

/** Marks the page with the module on screen. Every stylesheet of a module applies only under its own mark (scripts/css-scope.ts), so the
 *  three former applications' global styles cannot touch each other, and each still styles the whole page (the shell too) as before. */
export function markPage(module: ModuleName): void {
  document.documentElement.dataset.cdrModule = module;
  document.body.dataset.cdrModule = module;
}

/** Picks the module by the address. No wrapper element: the module's DOM is exactly what the original application rendered in #root. */
export function CdrApp() {
  const { pathname } = useLocation();
  const owner = pageOwner(pathname);
  useLayoutEffect(() => markPage(owner), [owner]);
  return (
    <Suspense fallback={null}>
      {owner === "import" ? <ImportModule /> : owner === "location" ? <LocationModule /> : <SearchModule />}
    </Suspense>
  );
}
