import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { describeZone, utcOffsetLabel, zoneChangeNotice } from "../../lib/cdr-import/timezone";

function json(body: unknown, status = 200) {
  return new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json" } });
}

const BASE_OPTIONS = {
  allowed_file_extensions: ["csv"], max_upload_size_mb: 100, max_files_per_upload: 20,
  contract_fields: ["a_party", "timestamp"], operators: [], format_overrides: ["auto", "csv"],
  supported_msisdn_rules: ["in-msisdn.v1", "np-msisdn.v1"],
};
const INDIA = { ...BASE_OPTIONS, msisdn_rule: "in-msisdn.v1", default_source_timezone: "Asia/Kolkata" };
const NEPAL = { ...BASE_OPTIONS, msisdn_rule: "np-msisdn.v1", default_source_timezone: "Asia/Kathmandu" };

describe("source timezone helpers", () => {
  it("describes the supported zones with their UTC offsets", () => {
    expect(utcOffsetLabel("Asia/Kolkata")).toBe("UTC+05:30");
    expect(utcOffsetLabel("Asia/Kathmandu")).toBe("UTC+05:45");
    expect(utcOffsetLabel("UTC")).toBe("UTC+00:00");
    expect(utcOffsetLabel("Not/AZone")).toBe("");
    expect(describeZone("Asia/Kolkata").title).toBe("India time (Asia/Kolkata, UTC+05:30)");
    expect(describeZone("Asia/Kathmandu").title).toBe("Nepal time (Asia/Kathmandu, UTC+05:45)");
    expect(describeZone("Asia/Kolkata").name).toBe("India time");
  });

  it("says that a change clears the confirmation", () => {
    expect(zoneChangeNotice("Asia/Kolkata", "Asia/Kolkata", true)).toBeNull();
    const cleared = zoneChangeNotice("Asia/Kolkata", "Asia/Kathmandu", true)!;
    expect(cleared).toContain("changed from Asia/Kolkata to Asia/Kathmandu");
    expect(cleared).toContain("confirmation of Asia/Kolkata was cleared");
    expect(cleared).toContain("confirm Asia/Kathmandu before processing");
    expect(zoneChangeNotice("Asia/Kolkata", "UTC", false)).toContain("not applied until you confirm");
    expect(zoneChangeNotice("Asia/Kolkata", "", true)).toContain("cannot be processed");
  });
});

describe("Import Wizard timezone (API mode, deployment profile)", () => {
  const fetchMock = vi.fn();
  let options = INDIA;
  let bodyOfProcess: unknown = null;

  beforeEach(() => {
    vi.stubEnv("VITE_DEMO_MODE", "false");
    vi.stubEnv("VITE_API_BASE_URL", "http://api.test");
    vi.stubGlobal("fetch", fetchMock);
    vi.resetModules();
    sessionStorage.clear();
    bodyOfProcess = null;
    fetchMock.mockImplementation(async (url: string, init?: RequestInit) => {
      if (url.endsWith("/auth/me")) return json({ subject: "alice", authenticated: true, all_cases: false, case_ids: ["CASE-A"], roles: [] });
      if (url.endsWith("/meta/import-options")) return json(options);
      if (url.includes("/process")) bodyOfProcess = init?.body;
      return json({});
    });
  });
  afterEach(() => { vi.unstubAllEnvs(); vi.unstubAllGlobals(); fetchMock.mockReset(); sessionStorage.clear(); });

  async function renderWizard() {
    const { AppStateProvider } = await import("../../state/cdr-import/AppState");
    const { AppRoutes } = await import("../../app/cdr-import/App");
    render(<MemoryRouter initialEntries={["/import/settings"]}><AppStateProvider><AppRoutes /></AppStateProvider></MemoryRouter>);
    return screen.findByRole("group", { name: "Timezone confirmation" });
  }
  const zoneSelect = () => screen.getByLabelText("Source timezone") as HTMLSelectElement;

  it("India profile: preselects Asia/Kolkata but does NOT confirm it", async () => {
    options = INDIA;
    const callout = await renderWizard();
    await waitFor(() => expect(zoneSelect()).toHaveValue("Asia/Kolkata"));
    expect(callout).toHaveTextContent("India time (Asia/Kolkata, UTC+05:30)");
    expect(callout).toHaveTextContent("Nothing is converted until you confirm");
    expect(callout).not.toHaveTextContent("Confirmed:");
    expect(screen.getByRole("button", { name: "Confirm Asia/Kolkata" })).toBeInTheDocument();
    expect(screen.getByText(/Timezone not confirmed/)).toBeInTheDocument();
  });

  it("India profile: an explicit click confirms the zone", async () => {
    options = INDIA;
    const user = userEvent.setup();
    const callout = await renderWizard();
    await user.click(await screen.findByRole("button", { name: "Confirm Asia/Kolkata" }));
    expect(callout).toHaveTextContent("Confirmed: timestamps without an offset are read as India time and stored in UTC.");
    expect(screen.getByText("Timezone confirmed: Asia/Kolkata.")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /^Confirm Asia/ })).not.toBeInTheDocument();
  });

  it("changing a confirmed zone clears the confirmation and says so", async () => {
    options = INDIA;
    const user = userEvent.setup();
    const callout = await renderWizard();
    await user.click(await screen.findByRole("button", { name: "Confirm Asia/Kolkata" }));
    await user.selectOptions(zoneSelect(), "Asia/Kathmandu");
    const notice = await screen.findByTestId("timezone-change-notice");
    expect(notice).toHaveTextContent("changed from Asia/Kolkata to Asia/Kathmandu");
    expect(notice).toHaveTextContent("confirmation of Asia/Kolkata was cleared");
    expect(callout).toHaveTextContent("differs from the zone proposed for this deployment (Asia/Kolkata)");
    expect(screen.getByRole("button", { name: "Confirm Asia/Kathmandu" })).toBeInTheDocument();
    expect(screen.getByText(/Timezone not confirmed/)).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Confirm Asia/Kathmandu" }));
    expect(screen.queryByTestId("timezone-change-notice")).not.toBeInTheDocument();
    expect(screen.getByText("Timezone confirmed: Asia/Kathmandu.")).toBeInTheDocument();
  });

  it("a zone the analyst cleared is not preselected again", async () => {
    options = INDIA;
    const user = userEvent.setup();
    await renderWizard();
    await waitFor(() => expect(zoneSelect()).toHaveValue("Asia/Kolkata"));
    await user.selectOptions(zoneSelect(), "");
    expect(zoneSelect()).toHaveValue("");
    expect(await screen.findByText("No source timezone selected")).toBeInTheDocument();
    expect(screen.getByText(/cannot be processed until you choose and confirm/)).toBeInTheDocument();
  });

  it("Nepal profile stays available: Asia/Kathmandu with the unchanged wording", async () => {
    options = NEPAL;
    const user = userEvent.setup();
    const callout = await renderWizard();
    await waitFor(() => expect(zoneSelect()).toHaveValue("Asia/Kathmandu"));
    expect(callout).toHaveTextContent("Nepal time (Asia/Kathmandu, UTC+05:45)");
    expect(callout).toHaveTextContent("Confirm that call times in these files are Nepal time");
    await user.click(screen.getByRole("button", { name: "Confirm Asia/Kathmandu" }));
    expect(callout).toHaveTextContent("Confirmed: timestamps without an offset are read as Nepal time and stored in UTC.");
    expect(screen.getByText("Timezone confirmed: Asia/Kathmandu.")).toBeInTheDocument();
  });

  it("without a proposal from the API nothing is preselected or confirmed", async () => {
    options = { ...BASE_OPTIONS } as typeof INDIA;
    delete (options as Partial<typeof INDIA>).default_source_timezone;
    const callout = await renderWizard();
    await screen.findByText("No source timezone selected");
    expect(zoneSelect()).toHaveValue("");
    expect(callout).not.toHaveTextContent("Confirmed:");
    expect(screen.getByRole("button", { name: "Choose a timezone" })).toBeDisabled();
    expect(bodyOfProcess).toBeNull();
  });

  describe("settings page layout (2026-11-17)", () => {
    it("is titled Import settings, shows the case as text and has no Summary card", async () => {
      options = INDIA;
      await renderWizard();
      expect(await screen.findByRole("heading", { name: "Import settings" })).toBeInTheDocument();
      expect(screen.getByText(/Step 2 of 4/)).toBeInTheDocument();
      expect(screen.getByTestId("wizard-case")).toHaveTextContent(/\S/);
      expect(screen.queryByRole("heading", { name: "Summary" })).not.toBeInTheDocument();
      expect(screen.getByRole("heading", { name: "Ready to continue?" })).toBeInTheDocument();
    });

    it("asks for the timezone and its confirmation in ONE place: no separate confirm checkbox", async () => {
      options = INDIA;
      const callout = await renderWizard();
      expect(callout).toContainElement(zoneSelect());
      expect(screen.queryByLabelText(/I confirm that timestamps without an offset/)).not.toBeInTheDocument();
      expect(screen.getAllByRole("button", { name: /^Confirm Asia/ })).toHaveLength(1);
    });

    it("keeps date order, date range, encoding, delimiter and header row under collapsed Advanced file settings", async () => {
      options = INDIA;
      await renderWizard();
      const advanced = (await screen.findByText("Advanced file settings")).closest("details") as HTMLDetailsElement;
      expect(advanced.open).toBe(false);
      for (const label of ["Date order", "Outside the date range"]) expect(advanced).toContainElement(screen.getByLabelText(label));
      expect(advanced).toContainElement(screen.getByLabelText("Date from"));
      expect(advanced).toContainElement(screen.getByLabelText("Header row"));
      expect(advanced).not.toContainElement(zoneSelect());
      expect(advanced).not.toContainElement(screen.getByLabelText("Operator"));
    });

    it("opens the advanced settings by itself when the date range is invalid", async () => {
      options = INDIA;
      const user = userEvent.setup();
      await renderWizard();
      const advanced = (await screen.findByText("Advanced file settings")).closest("details") as HTMLDetailsElement;
      await user.type(screen.getByLabelText("Date from"), "2026-06-10");
      await user.type(screen.getByLabelText("Date to"), "2026-06-01");
      expect(await screen.findByText(/Start date must be before end date/)).toBeInTheDocument();
      expect(advanced.open).toBe(true);
    });

    it("puts 'Process files immediately' next to the buttons, outside the form cards", async () => {
      options = INDIA;
      await renderWizard();
      const box = await screen.findByLabelText("Process files immediately after upload");
      expect(box.closest("details")).toBeNull();
      expect(box.closest(".card")).toBeNull();
    });
  });
});
