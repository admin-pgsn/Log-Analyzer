import { createContext, useContext, type ReactNode } from "react";

/** The case the current view belongs to (from the URL). It grants nothing: the backend
 * decides case access (C-09) on every request. */
const CaseContext = createContext<string | null>(null);

export function CaseProvider({ caseId, children }: { caseId: string; children: ReactNode }) {
  return <CaseContext.Provider value={caseId}>{children}</CaseContext.Provider>;
}

export function useCaseId(): string {
  const caseId = useContext(CaseContext);
  if (caseId === null) {
    throw new Error("useCaseId must be used inside a CaseProvider");
  }
  return caseId;
}
