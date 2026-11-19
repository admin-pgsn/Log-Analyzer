import type { Readiness } from "./importReadiness";

/** Result line of a FINISHED import (the Progress & results page shows the progress bar only while it runs). */
export interface OutcomeInput {
  status: string;
  fileCount: number;
  filesFailed: number;
  total: number;
  accepted: number;
  rejected: number;
  duplicates: number;
}

const reason = (text: string, short: string) => ({ text, short });

/** One honest sentence about what the import did, from the recorded counts. Never says "completed" for a failure. */
export function assessOutcome(i: OutcomeInput): Readiness {
  if (i.status === "rejected") {
    return { level: "blocked", title: "Import rejected", reasons: [reason("The files were not accepted for processing. See the message of each file below.", "rejected")] };
  }
  if (i.filesFailed > 0 || i.status === "failed") {
    const all = i.filesFailed >= i.fileCount || i.status === "failed";
    const reasons = [reason("Nothing from a failed file was imported. Correct the mapping and retry, or retry with the same settings.", "files failed")];
    if (i.accepted > 0) reasons.push(reason(`${i.accepted} row(s) of the other file(s) were imported.`, "partly imported"));
    return {
      level: "blocked",
      title: all ? "Import failed" : `Import incomplete: ${i.filesFailed} of ${i.fileCount} file(s) failed`,
      reasons,
    };
  }
  if (i.total === 0) {
    return { level: "warning", title: "The files contain no rows", reasons: [reason("Nothing was imported.", "no rows")] };
  }
  if (i.accepted === 0) {
    return {
      level: "blocked",
      title: "No row was imported",
      reasons: [reason(`${i.rejected} of ${i.total} rows were rejected and ${i.duplicates} were duplicates. Review the validation errors.`, "0 rows imported")],
    };
  }
  const reasons = [];
  if (i.rejected > 0) reasons.push(reason(`${i.rejected} row(s) were rejected: review the validation errors.`, "rows rejected"));
  if (i.duplicates > 0) reasons.push(reason(`${i.duplicates} duplicate row(s) were skipped (already in the case).`, "duplicates"));
  if (i.status === "completed_with_errors" && reasons.length === 0) {
    reasons.push(reason("The import finished with errors: see the message of each file below.", "errors"));
  }
  if (reasons.length) return { level: "warning", title: `Completed: ${i.accepted} of ${i.total} rows imported`, reasons };
  return { level: "ready", title: `Import completed: all ${i.accepted} rows accepted`, reasons: [] };
}
