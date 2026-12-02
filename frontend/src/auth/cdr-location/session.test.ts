import { describe, expect, it, vi } from "vitest";

import { createMockSession } from "../../dev-only/cdr-location/mockSession";
import { productionSession, resolveSession } from "./session";

const CREDENTIAL_WORDS = /token|bearer|authorization|password|secret|credential|subject/i;

describe("AuthSession", () => {
  it("production is always unavailable and never loads the development session", async () => {
    const loader = vi.fn(async () => createMockSession());
    const session = await resolveSession(false, loader);
    expect(session).toEqual({ kind: "unavailable", reason: "platform-session-contract-pending" });
    expect(loader).not.toHaveBeenCalled();
  });

  it("development uses the mock session", async () => {
    const session = await resolveSession(true, async () => createMockSession());
    expect(session.kind).toBe("dev-mock");
  });

  it("a failing development loader fails closed", async () => {
    const session = await resolveSession(true, async () => {
      throw new Error("boom");
    });
    expect(session).toBe(productionSession);
  });

  it("the mock session carries no credential and claims no identity", () => {
    const session = createMockSession();
    expect(Object.keys(session).sort()).toEqual(["kind", "label"]);
    expect(JSON.stringify(Object.keys(session))).not.toMatch(CREDENTIAL_WORDS);
    // Truthful DEV label: the dev-server proxy authenticates API requests; no credential in the browser.
    expect(session.kind === "dev-mock" && session.label).toContain("authenticated by the local development proxy");
    expect(session.kind === "dev-mock" && session.label).toContain("does not hold the session credential");
    expect(Object.isFrozen(session)).toBe(true);
  });

  it("the production session is frozen", () => {
    expect(Object.isFrozen(productionSession)).toBe(true);
  });
});
