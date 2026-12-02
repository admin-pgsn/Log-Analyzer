import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router";

import { AppRoutes } from "../../app/cdr-import/App";
import { DEMO_LATEST_IMPORT_ID } from "../../demo/cdr-import/demoData";
import { AppStateProvider } from "../../state/cdr-import/AppState";

function renderAt(path: string) {
  return render(
    <MemoryRouter initialEntries={[path]}>
      <AppStateProvider><AppRoutes /></AppStateProvider>
    </MemoryRouter>,
  );
}

const id = DEMO_LATEST_IMPORT_ID;

describe("Developer 1 screens", () => {
  it.each([
    ["/upload", "Upload files"],
    ["/import/settings", "Import settings"],
    ["/import/mapping", "Mapping & validation"],
    [`/imports/${id}/progress`, "Import Progress & Results"],
    ["/imports", "Import History"],
    [`/imports/${id}`, `Import ${id.slice(0, 8)}`],
    [`/imports/${id}/errors`, "Row-level Validation Errors"],
  ])("renders %s", async (path, heading) => {
    renderAt(path);
    expect(await screen.findByRole("heading", { level: 1, name: heading })).toBeInTheDocument();
  });

  it("sidebar shows only the six Developer 1 destinations", () => {
    renderAt("/upload");
    const nav = within(screen.getByRole("navigation"));
    expect(nav.getAllByRole("link").map((l) => l.textContent)).toEqual([
      "CDR Upload", "Import Wizard", "Field Mapping", "Import Progress", "Import History", "Validation Errors",
    ]);
  });

  it("marks demo data on data screens", async () => {
    renderAt("/imports");
    expect(await screen.findByText(/Demonstration data/)).toBeInTheDocument();
  });

  it("upload accepts files, flags unknown types for a format override, rejects empty files", async () => {
    const user = userEvent.setup({ applyAccept: false });
    renderAt("/upload");
    const input = await screen.findByTestId("file-input");
    await screen.findByText(/Accepted: \.csv/);
    await user.upload(input, [
      new File(["a,b\n1,2\n"], "calls.csv", { type: "text/csv" }),
      new File(["MZ"], "export.dat"),
      new File([], "empty.csv"),
    ]);
    expect(screen.getByText("calls.csv")).toBeInTheDocument();
    expect(screen.getByText("export.dat")).toBeInTheDocument();
    expect(screen.getByText("format override required")).toBeInTheDocument();
    expect(screen.getByText(/empty\.csv: File is empty/)).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: /Continue to settings/ }));
    expect(await screen.findByRole("heading", { name: "Import settings" })).toBeInTheDocument();
    // The wizard requires a format for the unknown extension before continuing.
    const next = await screen.findByRole("button", { name: /Continue to mapping/ });
    await screen.findByText(/unsupported extension/);
    expect(next).toBeDisabled();
    await user.selectOptions(screen.getByLabelText("File format"), "csv");
    expect(next).toBeEnabled();
  });

  it("history filters by status and opens details", async () => {
    const user = userEvent.setup();
    renderAt("/imports");
    await screen.findAllByText("DEMO-CASE-01", { selector: "td" });
    await user.selectOptions(screen.getByLabelText("Case scope"), "all");
    await user.selectOptions(screen.getByLabelText("Status"), "failed");
    // Filters reload from the data service (server-side in API mode).
    await waitFor(() => expect(screen.getAllByRole("row").slice(1)).toHaveLength(1));
    const rows = screen.getAllByRole("row").slice(1);
    await user.click(rows[0]);
    expect(await screen.findByText(/NO_MAPPED_FIELDS/)).toBeInTheDocument();
  });

  it("errors table shows row, field, original value and reason and filters by code", async () => {
    const user = userEvent.setup();
    renderAt(`/imports/${id}/errors`);
    await screen.findByRole("heading", { name: "Row-level Validation Errors" });
    await user.selectOptions(await screen.findByRole("option", { name: "INVALID_DURATION" }).then(
      () => screen.getByLabelText("Error code")), "INVALID_DURATION");
    await waitFor(() => expect(within(screen.getAllByRole("row")[1]).getByText("-5")).toBeInTheDocument());
    const firstRow = screen.getAllByRole("row")[1];
    // field (contract name) and source column both read "duration_seconds" here
    expect(within(firstRow).getByText("duration_seconds", { selector: "code" })).toBeInTheDocument();
    expect(within(firstRow).getByText("-5")).toBeInTheDocument();
    expect(within(firstRow).getByText(/non-negative whole number/)).toBeInTheDocument();
  });

  it("mapping preview flags invalid values after mapping a column", async () => {
    const user = userEvent.setup();
    renderAt("/import/mapping");
    await user.selectOptions(await screen.findByLabelText("Source column for duration_seconds"), "Duration");
    expect(await screen.findByText(/Row 5 · duration_seconds/)).toBeInTheDocument();
  });

  it("Auto-match keeps manual mappings and always reports what it did", async () => {
    const user = userEvent.setup();
    renderAt("/import/mapping");
    const aParty = await screen.findByLabelText("Source column for a_party");
    await user.selectOptions(aParty, "Caller");
    await user.click(screen.getByRole("button", { name: /Auto-match/ }));
    expect(screen.getByLabelText("Source column for a_party")).toHaveValue("Caller");  // not overwritten
    expect(await screen.findByText(/Existing mappings were kept/)).toBeInTheDocument();  // visible feedback
  });
});

describe("latest-import shortcuts", () => {
  it.each([["progress", "Import Progress & Results"], ["errors", "Row-level Validation Errors"]])(
    "/imports/latest/%s opens the newest import", async (view, heading) => {
      renderAt(`/imports/latest/${view}`);
      expect(await screen.findByRole("heading", { level: 1, name: heading })).toBeInTheDocument();
    });
});

describe("ASN.1 profile selection", () => {
  it("wizard requires an ASN.1 profile when the format is ASN.1", async () => {
    const user = userEvent.setup();
    renderAt("/import/settings");
    const format = await screen.findByLabelText("File format");
    // Demo options list the four default formats; select ASN.1 via a forced option for the test.
    const option = document.createElement("option");
    option.value = "asn1";
    option.textContent = "ASN1";
    format.appendChild(option);
    await user.selectOptions(format, "asn1");
    expect(await screen.findByLabelText("ASN.1 profile")).toBeInTheDocument();
    expect(screen.getByText(/No ASN.1 profile is configured/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /Continue to mapping/ })).toBeDisabled();
  });
});

describe("import wizard controls", () => {
  it("keeps file controls enabled, edits the header row and persists settings", async () => {
    const user = userEvent.setup();
    sessionStorage.clear();
    const { unmount } = renderAt("/import/settings");
    for (const label of ["CSV delimiter", "Excel worksheet", "Outside the date range", "Header row", "Text encoding"]) {
      expect(await screen.findByLabelText(label)).toBeEnabled();
    }
    const header = screen.getByLabelText("Header row");
    await user.clear(header);
    await user.type(header, "3");
    await user.selectOptions(screen.getByLabelText("CSV delimiter"), ";");
    expect(header).toHaveValue(3); // the summary card is gone: the control itself shows the edit
    unmount();
    renderAt("/import/settings");  // simulates a reload: settings come back from sessionStorage
    expect(await screen.findByLabelText("Header row")).toHaveValue(3);
    expect(screen.getByLabelText("CSV delimiter")).toHaveValue(";");
    sessionStorage.clear();
  });
});

describe("mandatory fields", () => {
  it("marks required fields and blocks the import until they are mapped", async () => {
    const user = userEvent.setup();
    renderAt("/import/mapping");
    expect(await screen.findAllByText("Required")).toHaveLength(2);
    expect(screen.getByText(/Map a_party, timestamp before starting/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /Start import/ })).toBeDisabled();
    await user.selectOptions(screen.getByLabelText("Source column for a_party"), "Caller");
    await user.selectOptions(screen.getByLabelText("Source column for timestamp"), "Start Time");
    expect(screen.getByRole("button", { name: /Start import/ })).toBeEnabled();
  });
});

describe("CDR Upload page: no explanatory cards", () => {
  it("has neither the 'Supported CDR formats' card nor the custody / upload notice, but keeps the accepted extensions and limits", async () => {
    renderAt("/upload");
    await screen.findByRole("heading", { name: "Upload files" });
    expect(await screen.findByText(/Accepted: \./)).toBeInTheDocument();  // accepted extensions stay in the drop zone card
    expect(screen.getByText(/up to \d+ files, \d+ MB each/)).toBeInTheDocument();  // so do the limits
    expect(screen.queryByText("Supported CDR formats")).not.toBeInTheDocument();
    expect(screen.queryByText(/Nothing is uploaded until you confirm/)).not.toBeInTheDocument();
    expect(screen.queryByText(/stored read-only and recorded in the chain/)).not.toBeInTheDocument();
  });
});

describe("CDR Upload page: one case, no stat cards, fixed action bar", () => {
  it("shows the case once (in the text), has no case card or stat cards, and says why Continue is disabled", async () => {
    renderAt("/upload");
    await screen.findByRole("heading", { name: "Upload files" });
    expect(screen.getByText(/Step 1 of 4/)).toBeInTheDocument();
    expect(screen.queryByText("Case association")).not.toBeInTheDocument();
    expect(document.querySelector(".summary-strip")).toBeNull();
    expect(screen.queryByText("Total size")).not.toBeInTheDocument();
    expect(screen.getByText(/Choose at least one file to continue/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /Continue to settings/ })).toBeDisabled();
    expect(await screen.findByText(/Selected files \(0 of \d+\)/)).toBeInTheDocument();
  });

  it("enables Continue once a file is selected and drops the reason", async () => {
    const user = userEvent.setup({ applyAccept: false });
    renderAt("/upload");
    const input = await screen.findByTestId("file-input");
    await screen.findByText(/Accepted: \.csv/);
    await user.upload(input, new File(["a,b\n1,2\n"], "calls.csv", { type: "text/csv" }));
    expect(await screen.findByText("calls.csv")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /Continue to settings/ })).toBeEnabled();
    expect(screen.queryByText(/Choose at least one file to continue/)).not.toBeInTheDocument();
  });
});
