/**
 * The eight main sections of the D3 application (master prompt, section 6). Each section groups
 * existing screens; every existing URL stays valid (routes.ts). Navigation never grants access:
 * the server decides every operation (no UI decision contract yet, M-03), so all sections are
 * listed and refused actions show the fixed 403 message.
 */
import type { CaseView, Route } from "./routes";

export type SectionId = "home" | "towers" | "location" | "records" | "investigation" | "reports" | "audit";

export type Section = {
  id: SectionId;
  title: string;
  description: string;
  /** Case screens of the section (empty: not case data). The first one is the entry point. */
  views: ReadonlyArray<CaseView | "map">;
};

export const SECTIONS: readonly Section[] = [
  {
    id: "home",
    title: "Home Dashboard",
    description: "Overview of the location modules, system status and recent tower import activity.",
    views: [],
  },
  {
    id: "towers",
    title: "Tower Import & Master Data",
    description: "CSV import with quarantine and independent release, tower register, history and verification.",
    views: [],
  },
  {
    id: "location",
    title: "Location Analysis",
    description: "Serving-tower map, geographic search and movement sequence of a case.",
    views: ["map", "geo-search", "movement"],
  },
  {
    id: "records",
    title: "CDR Records & Analysis",
    description: "Masked CDR records of an identifier with their serving-tower location status.",
    views: ["timeline"],
  },
  {
    id: "investigation",
    title: "Investigation & Correlation",
    description: "Common towers, co-location, data-quality anomalies and the investigation summary.",
    views: ["common-towers", "co-location", "anomalies", "summary"],
  },
  {
    id: "reports",
    title: "Reports & Evidence",
    description: "Development reports (not certified) and SHA-256 evidence verification.",
    views: ["reports", "evidence"],
  },
  {
    id: "audit",
    title: "Audit & Custody Trail",
    description: "Read-only audit events and chain of custody of the case.",
    views: ["audit", "custody"],
  },
];

export const CASE_SECTIONS = SECTIONS.filter((s) => s.views.length > 0);

export function sectionById(id: SectionId): Section {
  return SECTIONS.find((s) => s.id === id) as Section;
}

export function sectionOfView(view: CaseView | "map"): Section | undefined {
  return CASE_SECTIONS.find((s) => s.views.includes(view));
}

/** The section shown as active for a route (case overview: none of the case sections). */
export function sectionOfRoute(route: Route): SectionId | null {
  switch (route.kind) {
    case "home":
      return "home";
    case "towers":
      return "towers";
    case "case-map":
      return "location";
    case "case-view":
      return sectionOfView(route.view)?.id ?? null;
    default:
      return null;
  }
}
