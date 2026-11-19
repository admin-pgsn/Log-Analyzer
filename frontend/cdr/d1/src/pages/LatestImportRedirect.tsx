import { Navigate, useParams } from "react-router-dom";

import { ErrorNotice, Loading } from "../components/ui";
import { useAsync } from "../hooks/useAsync";
import { listImports } from "../services/importsService";
import { useAppState } from "../state/AppState";

/** /imports/latest/:view → the newest import of the selected case (newest overall if none). */
export function LatestImportRedirect() {
  const { view = "progress" } = useParams();
  const { selectedCase } = useAppState();
  const { data, loading, error } = useAsync(listImports, []);
  if (loading) return <Loading />;
  if (error) return <ErrorNotice title="Could not load imports." message={error} />;
  const latest = data?.find((i) => i.case_id === selectedCase) ?? data?.[0];
  if (!latest) return <div className="empty">No imports yet. Start with CDR Upload.</div>;
  return <Navigate to={`/imports/${latest.import_id}/${view === "errors" ? "errors" : "progress"}`} replace />;
}
