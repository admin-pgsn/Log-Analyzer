import type { AuthSession } from "../../auth/cdr-location/session";

/** Shows the session state. There is no login UI: production waits for the platform shell. */
export function SessionStatus({ session }: { session: AuthSession }) {
  if (session.kind === "dev-mock") {
    return (
      <div className="session session-dev" data-session="dev-mock">
        {session.label}
      </div>
    );
  }
  return (
    <div className="session session-unavailable" data-session="unavailable" role="status">
      Session unavailable – the platform session contract is pending.
    </div>
  );
}
