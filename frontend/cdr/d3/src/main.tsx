import "./styles.css";

import { StrictMode } from "react";
import { createRoot } from "react-dom/client";

import { App } from "./app/App";
import { stripBase } from "./app/routes"; // CDR-HOST
import { resolveSession } from "./auth/session";

async function start(): Promise<void> {
  // The mock session module is referenced ONLY inside this DEV branch, so production builds
  // do not contain it (checked by scripts/check-bundle.mjs).
  const session = await resolveSession(import.meta.env.DEV, async () => {
    if (import.meta.env.DEV) {
      const { createMockSession } = await import("./dev-only/mockSession");
      return createMockSession();
    }
    throw new Error("no development session in production");
  });
  const root = document.getElementById("root");
  if (!root) return;
  createRoot(root).render(
    <StrictMode>
      <App session={session} pathname={stripBase(window.location.pathname)} /* CDR-HOST: route without the /cdr-ui prefix */ />
    </StrictMode>,
  );
}

void start();
