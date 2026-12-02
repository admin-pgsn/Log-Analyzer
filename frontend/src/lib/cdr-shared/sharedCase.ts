/** Case context shared with the other CDR modules (frontend integration, FE-INT).
 * The cookie `cdr_it_case` is set by the shared sign-in; cookies ignore the port, so the case the user
 * picked in one module is the case selected in the others. Without that cookie (normal development,
 * tests) nothing is read or written. */
const NAME = "cdr_it_case";

export function sharedCase(): string {
  try {
    const match = document.cookie.match(new RegExp(String.raw`(?:^|;\s*)` + NAME + `=([^;]*)`));
    return match ? decodeURIComponent(match[1]) : "";
  } catch {
    return "";
  }
}

export function shareCase(caseId: string): void {
  try {
    if (caseId && sharedCase() && sharedCase() !== caseId) {
      document.cookie = `${NAME}=${encodeURIComponent(caseId)}; path=/; SameSite=Lax`;
    }
  } catch {
    // cookies unavailable: the case simply is not shared
  }
}
