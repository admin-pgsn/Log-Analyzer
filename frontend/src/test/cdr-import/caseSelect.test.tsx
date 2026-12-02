import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

function json(body: unknown, status = 200) {
  return new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json" } });
}

describe("Case selector (API mode): cases come from case management, none is created here", () => {
  const fetchMock = vi.fn();
  let me: Record<string, unknown> = {};

  beforeEach(() => {
    vi.stubEnv("VITE_DEMO_MODE", "false");
    vi.stubEnv("VITE_API_BASE_URL", "http://api.test");
    vi.stubGlobal("fetch", fetchMock);
    vi.resetModules();
    me = { subject: "alice", authenticated: true, all_cases: false, case_ids: ["CASE-A", "CASE-B"], roles: [] };
    fetchMock.mockImplementation(async (url: string) => (String(url).endsWith("/auth/me") ? json(me) : json({})));
  });

  afterEach(() => { vi.unstubAllEnvs(); vi.unstubAllGlobals(); fetchMock.mockReset(); sessionStorage.clear(); });

  async function renderSelect() {
    const { AppStateProvider } = await import("../../state/cdr-import/AppState");
    const { CaseSelect } = await import("../../components/cdr-import/CaseSelect");
    render(<AppStateProvider><CaseSelect id="case" className="select" /></AppStateProvider>);
  }

  it("lists only the user's cases: no 'Create New Case' option, no dialog", async () => {
    const user = userEvent.setup();
    await renderSelect();
    const select = await screen.findByRole("combobox");
    await waitFor(() => expect(screen.getByRole("option", { name: "CASE-B" })).toBeInTheDocument());
    expect([...select.querySelectorAll("option")].map((o) => o.textContent).filter((t) => t !== "Select a case")).toEqual(["CASE-A", "CASE-B"]);
    expect(screen.queryByText(/Create New Case/i)).not.toBeInTheDocument();
    await user.selectOptions(select, "CASE-B");
    expect(select).toHaveValue("CASE-B");
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
  });

  it("never calls POST /cases", async () => {
    const user = userEvent.setup();
    await renderSelect();
    await user.selectOptions(await screen.findByRole("combobox"), "CASE-A");
    expect(fetchMock.mock.calls.some(([u, i]) => String(u).endsWith("/cases") && i?.method === "POST")).toBe(false);
  });

  it("a token that grants every case types an existing case ID and gets no 'New case' button", async () => {
    me = { ...me, all_cases: true, case_ids: [] };
    await renderSelect();
    expect(await screen.findByPlaceholderText("Enter case ID")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /new case/i })).not.toBeInTheDocument();
  });

  it("with no accessible case it says so instead of offering to create one", async () => {
    me = { ...me, case_ids: [] };
    await renderSelect();
    expect(await screen.findByRole("option", { name: "No accessible cases" })).toBeInTheDocument();
    expect(screen.queryByText(/create/i)).not.toBeInTheDocument();
  });
});
