import { useAppState } from "../../state/cdr-import/AppState";

/** Case picker: the caller's cases, or free entry of an existing case ID when the token grants all cases.
 * Cases are created in case management, never here: this module only works on a case that already exists. */
export function CaseSelect({ id, className }: { id: string; className: string }) {
  const { cases, allCases, selectedCase, setSelectedCase } = useAppState();

  if (cases.length === 0 && allCases) {
    return (
      <input id={id} className={className.replace("select", "input")} value={selectedCase}
             placeholder="Enter case ID" onChange={(e) => setSelectedCase(e.target.value.trim())} />
    );
  }
  return (
    <select id={id} className={className} value={cases.includes(selectedCase) ? selectedCase : ""}
            onChange={(e) => setSelectedCase(e.target.value)}>
      {(cases.length === 0 || !cases.includes(selectedCase)) && (
        <option value="" disabled>{cases.length === 0 ? "No accessible cases" : "Select a case"}</option>)}
      {cases.map((c) => <option key={c} value={c}>{c}</option>)}
    </select>
  );
}
