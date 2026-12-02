import { FAILURE_TEXT, type ApiFailure } from "../../api/cdr-location/request";
import type { CallState } from "../../api/cdr-location/useApiCall";

/** Fixed error text for a failed call. Never shows server messages or submitted values. */
export function FailureMessage({ failure }: { failure: ApiFailure }) {
  return (
    <div role="alert" className="api-error" data-failure={failure.kind}>
      <p>
        {FAILURE_TEXT[failure.kind]}
        {failure.status !== null && <span className="api-error-status"> (HTTP {failure.status})</span>}
      </p>
      {failure.issues.length > 0 && (
        <ul className="api-error-issues">
          {failure.issues.map((issue, index) => (
            <li key={index}>
              <code>{issue}</code>
            </li>
          ))}
        </ul>
      )}
      {failure.requestId && <p className="api-error-request">Request id: {failure.requestId}</p>}
    </div>
  );
}

/** Loading / error display for a call; renders nothing when idle or successful. */
export function CallStatus({ state, label = "Loading…" }: { state: CallState<unknown>; label?: string }) {
  if (state.status === "loading") {
    return (
      <p role="status" className="loading" data-state="loading">
        {label}
      </p>
    );
  }
  if (state.status === "error") {
    return <FailureMessage failure={state.failure} />;
  }
  return null;
}

export function EmptyState({ children }: { children: string }) {
  return (
    <p className="empty-state" data-state="empty">
      {children}
    </p>
  );
}

/** Client-side form problem (fixed text; the typed value is never repeated). */
export function FormProblem({ problem }: { problem: string | null }) {
  if (!problem) return null;
  return (
    <p role="alert" className="form-problem">
      {problem}
    </p>
  );
}
