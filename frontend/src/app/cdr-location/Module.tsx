import "../../styles/cdr-location/styles.css";

import { useEffect, useState } from "react";
import { useLocation } from "react-router";

import { App } from "./App";
import { type AuthSession, resolveSession } from "../../auth/cdr-location/session";

/** The location & reports screens. Their own security checks and their own addresses are unchanged; the path comes from the router. */
export default function LocationModule() {
  const { pathname } = useLocation();
  const [session, setSession] = useState<AuthSession | null>(null);
  useEffect(() => {
    let live = true;
    void resolveSession(import.meta.env.DEV, async () => {
      if (import.meta.env.DEV) {
        // The mock session module is referenced ONLY inside this DEV branch, so production builds do not contain it
        // (checked by scripts/check-bundle.mjs).
        const { createMockSession } = await import("../../dev-only/cdr-location/mockSession");
        return createMockSession();
      }
      throw new Error("no development session in production");
    }).then((resolved) => live && setSession(resolved));
    return () => {
      live = false;
    };
  }, []);
  return session ? <App session={session} pathname={pathname} /> : null;
}
