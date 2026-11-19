/**
 * AuthSession (Phase 0 Step 9).
 *
 * D3 has NO login UI and implements NO authentication. The real session will come from the
 * future platform shell (contracts C-10 / C-13, not agreed - decision O-11). Until then:
 *
 * - production: the session is always "unavailable" (fail closed);
 * - development: a mock session (src/dev-only/mockSession.ts) lets the shell render. It holds
 *   no token or credential, never calls the backend and never claims to be authenticated.
 *
 * Neither variant carries anything that could be sent as a credential.
 */

export type AuthSession =
  | { readonly kind: "unavailable"; readonly reason: "platform-session-contract-pending" }
  | { readonly kind: "dev-mock"; readonly label: string };

export const productionSession: AuthSession = Object.freeze({
  kind: "unavailable",
  reason: "platform-session-contract-pending",
});

export type DevSessionLoader = () => Promise<AuthSession>;

/** Production always resolves to the unavailable session; the loader is used only in dev. */
export async function resolveSession(
  isDev: boolean,
  loadDevSession: DevSessionLoader,
): Promise<AuthSession> {
  if (!isDev) {
    return productionSession;
  }
  try {
    const session = await loadDevSession();
    return session.kind === "dev-mock" ? session : productionSession;
  } catch {
    return productionSession; // fail closed
  }
}
