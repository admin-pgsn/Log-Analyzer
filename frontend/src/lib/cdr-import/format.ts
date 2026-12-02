import type { ImportStatus, FileStatus } from "../../types/cdr-import/api";

export function formatBytes(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`;
  const units = ["KB", "MB", "GB"];
  let value = bytes / 1024;
  let unit = 0;
  while (value >= 1024 && unit < units.length - 1) {
    value /= 1024;
    unit += 1;
  }
  return `${value.toFixed(value < 10 ? 1 : 0)} ${units[unit]}`;
}

export function formatDateTime(iso: string | null): string {
  if (!iso) return "—";
  return new Date(iso).toLocaleString(undefined, {
    year: "numeric", month: "short", day: "2-digit", hour: "2-digit", minute: "2-digit",
  });
}

export const formatNumber = (n: number) => n.toLocaleString();

export const shortId = (id: string) => id.slice(0, 8);

export function statusLabel(status: ImportStatus | FileStatus): string {
  return status.replace(/_/g, " ").replace(/^\w/, (c) => c.toUpperCase());
}

export function fileExtension(name: string): string {
  const dot = name.lastIndexOf(".");
  return dot >= 0 ? name.slice(dot + 1).toLowerCase() : "";
}

/** Share of processed rows; files without totals count by status only. */
export function fileProgress(status: FileStatus, processed: number, total: number): number {
  if (status === "completed" || status === "completed_with_errors" || status === "failed") return 100;
  if (status === "received") return 0;
  return total > 0 ? Math.min(99, Math.round((processed / total) * 100)) : 10;
}
