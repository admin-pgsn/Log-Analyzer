/**
 * Inline SVG icons (no icon font, no external request, CSP-safe). Decorative: aria-hidden.
 * Simple 24x24 line icons drawn with currentColor.
 */
export type IconName =
  | "home"
  | "tower"
  | "location"
  | "records"
  | "investigation"
  | "reports"
  | "audit"
  | "upload"
  | "check"
  | "clock"
  | "alert"
  | "case"
  | "map";

const PATHS: Record<IconName, string> = {
  home: "M3 11 12 4l9 7M5 10v10h5v-6h4v6h5V10",
  tower: "M12 3v18M8 21l4-12 4 12M9 15h6M7 6a7 7 0 0 1 10 0M5 4a10 10 0 0 1 14 0",
  location: "M12 21s-7-6.2-7-11a7 7 0 0 1 14 0c0 4.8-7 11-7 11zM12 12.5a2.5 2.5 0 1 0 0-5 2.5 2.5 0 0 0 0 5z",
  records: "M5 3h10l4 4v14H5zM15 3v4h4M8 11h8M8 15h8M8 19h5",
  investigation: "M10.5 17a6.5 6.5 0 1 0 0-13 6.5 6.5 0 0 0 0 13zM15.5 15.5 21 21M8 10.5h5M10.5 8v5",
  reports: "M6 3h9l3 3v15H6zM9 9h6M9 13h6M9 17h3",
  audit: "M12 3 4 6v6c0 5 3.5 8 8 9 4.5-1 8-4 8-9V6zM8.5 12l2.5 2.5 4.5-5",
  upload: "M12 16V4M7 9l5-5 5 5M4 20h16",
  check: "M5 12.5 10 17l9-10",
  clock: "M12 21a9 9 0 1 0 0-18 9 9 0 0 0 0 18zM12 7v5l3 2",
  alert: "M12 3 2 20h20zM12 9v5M12 17.5v.5",
  case: "M4 7h16v13H4zM9 7V4h6v3M4 12h16",
  map: "M3 6l6-3 6 3 6-3v15l-6 3-6-3-6 3zM9 3v15M15 6v15",
};

export function Icon({ name, size = 18, className }: { name: IconName; size?: number; className?: string }) {
  return (
    <svg
      className={`icon${className ? ` ${className}` : ""}`}
      width={size}
      height={size}
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth={1.8}
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
      focusable="false"
    >
      <path d={PATHS[name]} />
    </svg>
  );
}

export const SECTION_ICONS: Record<string, IconName> = {
  home: "home",
  towers: "tower",
  location: "location",
  records: "records",
  investigation: "investigation",
  reports: "reports",
  audit: "audit",
};
