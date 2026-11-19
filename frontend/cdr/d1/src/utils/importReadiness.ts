/** One status for the mapping page: can the import start, and if not (or only with warnings), why.
 *
 * The page used to show a green "Ready to import" banner whenever the MAPPING was fine, while the preview said that every
 * row would be rejected and processing would fail for lack of a confirmed timezone. This module is the single place that
 * combines all of it. Pure and side-effect free (unit tested); the page renders the result and runs the actions.
 */

export type ReadinessLevel = "ready" | "warning" | "blocked";
export type ReadinessActionId = "confirm-timezone" | "switch-case";

export interface ReadinessReason {
  /** Full sentence shown in the status bar. */
  text: string;
  /** A few words for the disabled Start button ("0 importable rows"). */
  short: string;
  action?: { id: ReadinessActionId; label: string };
}

export interface Readiness {
  level: ReadinessLevel;
  title: string;
  reasons: ReadinessReason[];
}

export interface ReadinessInput {
  hasSource: boolean;
  missingRequired: string[];
  /** Groups of target fields that use the same source column. */
  duplicates: string[][];
  /** Messages of the field-level checks that block the import (wrong type of values). */
  blocking: string[];
  /** The preview matches the current mapping and loaded without error. */
  previewCurrent: boolean;
  /** The preview exists but the mapping changed after it. */
  previewStale: boolean;
  checked: number;
  accepted: number;
  rejected: number;
  warnings: number;
  /** Local times without an offset and without a confirmed source timezone (server preview). */
  timezoneUnresolved: number;
  /** The zone the "Confirm" action would confirm (selected zone, else the deployment's proposal); "" = none. */
  timezoneToConfirm: string;
  /** Files will be processed right after the upload (always true when retrying a failed file). */
  processingNow: boolean;
  /** Retry mode uses the settings of the original import: the timezone cannot be confirmed here. */
  retry: boolean;
  /** Every rejected row failed the case check: the file names a different case than this import. */
  caseMismatch: { fileCase: string; importCase: string; canSwitch: boolean } | null;
}

export function assessReadiness(i: ReadinessInput): Readiness {
  const blocked: ReadinessReason[] = [];
  const warnings: ReadinessReason[] = [];

  if (!i.hasSource) blocked.push({ text: "Choose the files and a case first.", short: "no files" });
  if (i.missingRequired.length) {
    blocked.push({
      text: `Map ${i.missingRequired.join(", ")} before starting the import (shared CDR contract).`,
      short: "required fields not mapped",
    });
  }
  if (i.duplicates.length) {
    blocked.push({
      text: `${i.duplicates.map((t) => t.join(" and ")).join("; ")} use the same column. Map each column to one field only.`,
      short: "a column is mapped twice",
    });
  }
  if (i.blocking.length) {
    blocked.push({
      text: `The mapping does not fit the data. ${i.blocking.join(" ")} Correct the mapping and re-validate.`,
      short: "mapping does not fit the data",
    });
  }
  if (i.previewStale) {
    blocked.push({
      text: "Preview is out of date: the mapping changed after the last validation. Select Re-validate preview; Start import stays disabled until then.",
      short: "preview out of date",
    });
  } else if (!i.previewCurrent) {
    blocked.push({ text: "The preview did not complete. Fix the cause shown above, then re-validate.", short: "preview not available" });
  }

  const previewUsable = i.previewCurrent && !i.previewStale;
  if (previewUsable && i.checked > 0 && i.accepted === 0) {
    if (i.caseMismatch) {
      const { fileCase, importCase, canSwitch } = i.caseMismatch;
      blocked.push({
        text:
          `Every checked row was rejected: the case_id in the file (${fileCase}) differs from this import's case (${importCase}). `
          + (canSwitch
            ? `Switch the import to case ${fileCase} if that is where these records belong, or correct the case_id column in the source file.`
            : "Correct the case_id column in the source file, or choose the case it names in the header. Rows of another case are never imported."),
        short: "0 importable rows (case mismatch)",
        ...(canSwitch ? { action: { id: "switch-case" as const, label: `Switch to case ${fileCase}` } } : {}),
      });
    } else {
      blocked.push({
        text: `No row of the preview passes validation (${i.rejected} of ${i.checked} rejected). Fix the causes listed under Validation results.`,
        short: "0 importable rows",
      });
    }
  }

  if (previewUsable && i.timezoneUnresolved > 0) {
    const noun = `${i.timezoneUnresolved} local time(s) without an offset and no confirmed source timezone`;
    if (i.processingNow) {
      blocked.push({
        text: `${noun}: processing would fail. ${i.retry ? "This retry uses the settings of the original import." : "Confirm the timezone of these files."}`,
        short: "timezone not confirmed",
        ...(!i.retry && i.timezoneToConfirm
          ? { action: { id: "confirm-timezone" as const, label: `Confirm ${i.timezoneToConfirm}` } } : {}),
      });
    } else {
      warnings.push({
        text: `${noun}: the files will only be stored; they cannot be processed until the timezone is confirmed.`,
        short: "timezone not confirmed",
      });
    }
  }
  if (previewUsable && i.rejected > 0 && i.accepted > 0) {
    warnings.push({
      text: `${i.rejected} of ${i.checked} checked rows are rejected and will be listed as errors; ${i.accepted} pass.`,
      short: "some rows rejected",
    });
  }
  if (previewUsable && i.warnings > 0) {
    warnings.push({ text: `${i.warnings} warning(s) will be recorded with the import.`, short: "warnings" });
  }

  if (blocked.length) return { level: "blocked", title: "Cannot import yet", reasons: blocked };
  if (warnings.length) return { level: "warning", title: "Ready to import, with warnings", reasons: warnings };
  return { level: "ready", title: "Ready to import", reasons: [] };
}

/** The file's case when EVERY rejected preview row failed the case check, else null. */
export function caseMismatchOf(
  issues: Array<{ code: string; value: string | null }>,
  accepted: number,
  rejected: number,
): string | null {
  if (accepted > 0 || rejected === 0) return null;
  const mismatches = issues.filter((x) => x.code === "CASE_ID_MISMATCH");
  return mismatches.length > 0 && mismatches[0].value ? mismatches[0].value : null;
}

export interface IssueGroup<T> {
  key: string;
  severity: "error" | "warning";
  code: string;
  field: string | null;
  count: number;
  reason: string;
  samples: T[];
}

/** Validation issues grouped by rule: errors first, then warnings; each group keeps its first few examples. */
export function groupIssues<T extends { row: number | null; field: string | null; code: string; reason: string; severity: "error" | "warning" }>(
  issues: T[],
  sampleSize = 3,
): Array<IssueGroup<T>> {
  const groups = new Map<string, IssueGroup<T>>();
  for (const issue of issues) {
    const key = `${issue.severity}|${issue.code}|${issue.field ?? ""}`;
    let group = groups.get(key);
    if (!group) {
      group = { key, severity: issue.severity, code: issue.code, field: issue.field, count: 0, reason: issue.reason, samples: [] };
      groups.set(key, group);
    }
    group.count += 1;
    if (group.samples.length < sampleSize) group.samples.push(issue);
  }
  return [...groups.values()].sort((a, b) => (a.severity === b.severity ? b.count - a.count : a.severity === "error" ? -1 : 1));
}
