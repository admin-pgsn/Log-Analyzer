import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { useState } from "react";
import { afterEach, describe, expect, it } from "vitest";

import { suggestionsFromResponse } from "../../components/cdr-location/activeNumbers";
import { EntityFields, newEntity, type EntityDraft } from "../../components/cdr-location/forms";
import { batchCountsText, batchStatusText, shortWhen, unlocatedReason } from "../../components/cdr-location/format";
import { envelope, fillIdentifiers, IDENTIFIERS, LOCATION_META, mockApi } from "../../test/cdr-location/mockApi";
import { CommonTowersScreen } from "./CommonTowersScreen";
import { AnomaliesScreen, ruleName } from "./AnomaliesScreen";
import { AuditScreen } from "./AuditScreen";
import { CustodyScreen } from "./CustodyScreen";
import { LifecycleTimeline, eventName, targetText } from "./EventTable";
import { ReportsScreen } from "./ReportsScreen";
import { CoLocationScreen } from "./CoLocationScreen";
import { GeoSearchScreen, circleOutline } from "./GeoSearchScreen";
import { TimelineScreen } from "./TimelineScreen";
import { NumberFormatHint } from "../../components/cdr-location/NumberFormatHint";
import { eventTime, fileSize, shortRef } from "../../components/cdr-location/format";
import { MovementScreen } from "./MovementScreen";
import { TowersScreen } from "./TowersScreen";

afterEach(cleanup);

describe("number suggestions (the case's most active numbers)", () => {
  it("reads the service answer and ignores anything unexpected", () => {
    expect(suggestionsFromResponse({ contacts: [{ contact_number: "919000000001", total_count: 9 }, { contact_number: "", total_count: 1 }, { nope: 1 }] }))
      .toEqual([{ number: "919000000001", count: 9 }]);
    expect(suggestionsFromResponse(null)).toEqual([]);
    expect(suggestionsFromResponse({ contacts: "x" })).toEqual([]);
  });

  it("offers them as a drop-down on a phone number box while typing any other value still works", () => {
    function Host() {
      const [entities, setEntities] = useState<EntityDraft[]>([newEntity()]);
      return <EntityFields entities={entities} onChange={setEntities} min={1} max={1} suggestions={[{ number: "919000000001", count: 9 }]} />;
    }
    const { container } = render(<Host />);
    const input = screen.getByLabelText("Identifier 1") as HTMLInputElement;
    const list = document.getElementById(input.getAttribute("list") ?? "none");
    expect(list?.querySelector("option")?.getAttribute("label")).toBe("919000000001 · 9 records");
    fireEvent.change(input, { target: { value: "919123456789" } });
    expect(input.value).toBe("919123456789");
    expect(screen.getByRole("option", { name: "Phone number" })).toBeTruthy(); // not "MSISDN"
    expect(container.textContent).not.toContain("MSISDN");
  });
});

describe("plain wording and defaults on the query pages", () => {
  it("Movement starts on the last 12 months, says 'Number or device' and has no banner above the form", () => {
    const api = mockApi([]);
    const { container } = render(<MovementScreen caseId="SAMPLE-CASE-001" fetchImpl={api.fetchImpl} />);
    const from = screen.getByLabelText("From") as HTMLInputElement;
    const to = screen.getByLabelText("To") as HTMLInputElement;
    expect(from.value).toMatch(/^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}/);
    const days = (Date.parse(to.value) - Date.parse(from.value)) / 86_400_000;
    expect(days).toBeGreaterThan(364);
    expect(days).toBeLessThanOrEqual(366);
    expect(screen.getByText(/Number or device/)).toBeTruthy();
    expect(container.querySelectorAll(".notice")).toHaveLength(0);
    expect(container.textContent).not.toMatch(/sent only|request body|UTC offset/);
  });

  it("Common towers explains site versus cell and has no banner above the form", () => {
    const api = mockApi([]);
    const { container } = render(<CommonTowersScreen caseId="SAMPLE-CASE-001" fetchImpl={api.fetchImpl} />);
    expect(screen.getByText(/site – every cell at one location/)).toBeTruthy();
    expect(screen.getByText(/cell – each individual cell/)).toBeTruthy();
    expect(container.querySelectorAll(".notice")).toHaveLength(0);
  });

  it("Movement and Geographic search point to the tower import when nothing is found", async () => {
    for (const [ui, body, button, fill] of [
      [(f: never) => <MovementScreen caseId="SAMPLE-CASE-001" fetchImpl={f} />, { stays: [], segments: [], partial: false }, "Show trajectory", () => fillIdentifiers([IDENTIFIERS[2]])],
      [(f: never) => <GeoSearchScreen caseId="SAMPLE-CASE-001" fetchImpl={f} />, [], "Search area", () => {
        fireEvent.change(screen.getByLabelText("Centre latitude"), { target: { value: "27.7" } });
        fireEvent.change(screen.getByLabelText("Centre longitude"), { target: { value: "85.3" } });
        fireEvent.change(screen.getByLabelText("Radius (km, max 50)"), { target: { value: "2" } });
      }],
    ] as const) {
      const api = mockApi([{ match: /./, method: "POST", body: envelope(body, LOCATION_META, { limit: 100, next_cursor: null }) }]);
      const { container } = render(ui(api.fetchImpl as never));
      expect(container.querySelector("[data-notice='tower-data']")).toBeNull(); // not above the form
      fill();
      fireEvent.click(screen.getByRole("button", { name: button }));
      await waitFor(() => expect(container.querySelector("[data-notice='tower-data']")).not.toBeNull());
      expect(container.querySelector("[data-notice='tower-data'] a")?.getAttribute("href")).toBe("/towers");
      cleanup();
    }
  });
});

describe("Geographic search drawing helpers", () => {
  it("draws a circle as a closed ring of 48 points around its centre", () => {
    const ring = circleOutline(27.7, 85.3, 2000);
    expect(ring).toHaveLength(48);
    const north = Math.max(...ring.map(([lat]) => lat));
    expect(north).toBeCloseTo(27.7 + 2000 / 111_320, 4);
  });
});

describe("Tower master data page", () => {
  it("opens on the tower list with two tabs, keeps both panels mounted and folds the rare filters", async () => {
    const api = mockApi([
      { match: /\/towers\/imports/, method: "GET", body: envelope([], {}, { limit: 20, next_cursor: null }) },
      { match: /\/towers\?/, method: "GET", body: envelope([], {}, { limit: 50, next_cursor: null }) },
    ]);
    const { container } = render(<TowersScreen fetchImpl={api.fetchImpl} />);
    expect(screen.getByRole("heading", { level: 2, name: "Tower master data" })).toBeTruthy();
    const tabs = screen.getAllByRole("tab").map((t) => `${t.textContent}:${t.getAttribute("aria-selected")}`);
    expect(tabs).toEqual(["Tower list:true", "Import towers:false"]);
    expect(container.querySelector("[aria-label='Import towers'].is-inactive")).not.toBeNull();
    expect(container.querySelector("[aria-label='Tower list'].is-inactive")).toBeNull();
    fireEvent.click(screen.getByRole("tab", { name: "Import towers" }));
    expect(container.querySelector("[aria-label='Tower list'].is-inactive")).not.toBeNull();
    expect(container.querySelector("[aria-label='Import towers'].is-inactive")).toBeNull();
    // the common filters are in the open, the rest is folded
    const more = container.querySelector("details[data-section='more-filters']") as HTMLDetailsElement;
    expect(more.open).toBe(false);
    for (const label of ["MCC", "MNC", "Operator code"]) expect(more.contains(screen.getByLabelText(label))).toBe(true);
    for (const label of ["District", "Generation", "Verification status"]) expect(more.contains(screen.getByLabelText(label))).toBe(false);
    // the upload form uses plain words; the number formats are folded
    expect(screen.getByLabelText("Where the list comes from")).toBeTruthy();
    expect(container.textContent).not.toMatch(/Area code base|gNB id bits|Actions are decided by the server/);
    const formats = container.querySelector("details[data-section='format-options']") as HTMLDetailsElement;
    expect(formats.open).toBe(false);
    expect(formats.contains(screen.getByLabelText("Area codes (LAC / TAC) are written in"))).toBe(true);
  });

  it("shows earlier imports in words, the newest five first", async () => {
    const batch = (i: number, status: string) => ({
      batch_id: `0000000${i}-0000-4000-8000-000000000000`, status, source_type: "operator_list", validate_only: false,
      created_at: `2026-11-1${i}T10:41:28.599587+00:00`, counts: { total: 4, accepted: 4, rejected: 0, warnings: 0, new_versions: 4, closed_versions: 0, unchanged: 0 },
    });
    const items = [batch(1, "completed"), batch(2, "rejected_duplicate"), batch(3, "partially_completed"), batch(4, "completed"), batch(5, "completed"), batch(6, "completed")];
    const api = mockApi([
      { match: /\/towers\/imports/, method: "GET", body: envelope(items, {}, { limit: 20, next_cursor: null }) },
      { match: /\/towers\?/, method: "GET", body: envelope([], {}, { limit: 50, next_cursor: null }) },
    ]);
    const { container } = render(<TowersScreen fetchImpl={api.fetchImpl} />);
    expect(await screen.findByText("Rejected: this file was already imported")).toBeTruthy();
    expect(screen.getByText("Partly imported (some rows rejected)")).toBeTruthy();
    expect(container.textContent).not.toMatch(/rejected_duplicate|new_versions|closed_versions|\.599587/);
    expect(screen.getAllByText("4 rows · 4 added").length).toBeGreaterThan(0);
    expect(screen.getAllByRole("button", { name: "Open batch" })).toHaveLength(5);
    fireEvent.click(screen.getByRole("button", { name: "Show all 6 imports" }));
    expect(screen.getAllByRole("button", { name: "Open batch" })).toHaveLength(6);
  });
});

describe("wording helpers", () => {
  it("name the reasons, statuses, counts and dates in words", () => {
    expect(unlocatedReason("no_tower_match")).toBe("tower not found in the tower file");
    expect(unlocatedReason("some_new_reason")).toBe("some new reason");
    expect(batchStatusText("completed")).toBe("Completed");
    expect(batchStatusText("completed", true)).toBe("Completed (check only)");
    expect(batchStatusText("awaiting_release")).toBe("PENDING REVIEW (awaiting_release)");
    expect(batchCountsText({ total: 4, new_versions: 4, rejected: 0, warnings: 0, unchanged: 0, closed_versions: 0 })).toBe("4 rows · 4 added");
    expect(batchCountsText({ total: 1, rejected: 1, new_versions: 0 })).toBe("1 row · 1 rejected");
    expect(batchCountsText(undefined)).toBe("–");
    expect(shortWhen("2026-11-11T10:41:28.599587+00:00")).toMatch(/^\d{2} \w{3} 2026, \d{2}:\d{2}/);
    expect(shortWhen(null)).toBe("–");
  });
});

describe("Timeline and co-location", () => {
  it("hint about the country code appears only for a short phone number, and never repeats it", () => {
    const { container, rerender } = render(<NumberFormatHint entities={[{ kind: "msisdn", value: "9123456780" }]} />);
    expect(container.textContent).toMatch(/country code/);
    expect(container.textContent).not.toContain("9123456780");
    rerender(<NumberFormatHint entities={[{ kind: "msisdn", value: "919000000001" }]} />);
    expect(container.textContent).toBe("");
    rerender(<NumberFormatHint entities={[{ kind: "imei", value: "35693803" }]} />);
    expect(container.textContent).toBe("");
  });

  it("Timeline: plain title, 12-month period, event types as chips, rows per page folded, no banner above the form", () => {
    const api = mockApi([]);
    const { container } = render(<TimelineScreen caseId="SAMPLE-CASE-001" fetchImpl={api.fetchImpl} />);
    expect(screen.getByRole("heading", { level: 2, name: "Timeline" })).toBeTruthy();
    expect((screen.getByLabelText("From") as HTMLInputElement).value).toMatch(/^\d{4}-\d{2}-\d{2}T/);
    expect(screen.getByLabelText("Calls")).toBeTruthy();
    expect(container.querySelectorAll(".notice")).toHaveLength(0);
    const more = container.querySelector("details[data-section='more-options']") as HTMLDetailsElement;
    expect(more.open).toBe(false);
    expect(more.contains(screen.getByLabelText(/Rows per page/))).toBe(true);
  });

  it("Timeline: an empty result for a short number explains the country code", async () => {
    const api = mockApi([{ match: /./, method: "POST", body: envelope([], LOCATION_META, { limit: 100, next_cursor: null }) }]);
    const { container } = render(<TimelineScreen caseId="SAMPLE-CASE-001" fetchImpl={api.fetchImpl} />);
    fillIdentifiers(["9000000001"]);
    fireEvent.click(screen.getByRole("button", { name: "Show timeline" }));
    await waitFor(() => expect(container.querySelector("[data-hint='number-format']")).not.toBeNull());
  });

  it("Co-location: quick time windows fill the seconds box and none is preselected; the form has no banner", () => {
    const api = mockApi([]);
    const { container } = render(<CoLocationScreen caseId="SAMPLE-CASE-001" fetchImpl={api.fetchImpl} />);
    const input = screen.getByLabelText(/Time window in seconds/) as HTMLInputElement;
    expect(input.value).toBe("");
    expect(screen.getAllByRole("button").filter((b) => b.getAttribute("aria-pressed") === "true")).toHaveLength(0);
    fireEvent.click(screen.getByRole("button", { name: "5 minutes" }));
    expect(input.value).toBe("300");
    expect(screen.getByRole("button", { name: "5 minutes" }).getAttribute("aria-pressed")).toBe("true");
    expect(container.querySelectorAll(".notice")).toHaveLength(0);
    expect(screen.getByText(/site – every cell at one location/)).toBeTruthy();
    expect(container.textContent).not.toMatch(/1–86400|no default|Geographic site/);
  });

  it("shows event times to the second and shortens a UUID", () => {
    expect(eventTime("2026-10-01T09:00:07+05:30")).toMatch(/^01 Oct 2026, \d{2}:\d{2}:07/);
    expect(shortRef("123e4567-e89b-42d3-a456-426614174000")).toBe("123e4567");
    expect(shortRef("EV-1")).toBe("EV-1");
  });
});

describe("Location anomalies page", () => {
  it("has no banner above the form, a 12-month period, the movement checks folded with plain labels and no default limits", () => {
    const api = mockApi([]);
    const { container } = render(<AnomaliesScreen caseId="SAMPLE-CASE-001" fetchImpl={api.fetchImpl} />);
    expect(screen.getByRole("heading", { level: 2, name: "Location anomalies" })).toBeTruthy();
    expect(container.querySelectorAll(".notice")).toHaveLength(0);
    expect((screen.getByLabelText("From") as HTMLInputElement).value).toMatch(/^\d{4}-\d{2}-\d{2}T/);
    const move = container.querySelector("details[data-section='movement-fields']") as HTMLDetailsElement;
    expect(move.open).toBe(false);
    for (const label of ["Impossible travel – faster than (km/h)", "Only count moves farther than (km)", "Rapid tower change – within (seconds)", "Same number in two places – within (seconds)"]) {
      const input = screen.getByLabelText(label) as HTMLInputElement;
      expect(move.contains(input)).toBe(true);
      expect(input.value).toBe(""); // the analyst sets the limits: no default
    }
    expect(container.textContent).not.toMatch(/LA-0\d|optional\) \(optional|PENDING/);
  });

  it("names the movement checks in words and shows the cases found in a readable table", async () => {
    expect(ruleName("LA-01")).toBe("Impossible travel");
    expect(ruleName("DQ-02", "Canonical cell without a tower version (details)")).toBe("Canonical cell without a tower version");
    const finding = { rule_id: "LA-01", rule_version: "d3-location-v1", category: "movement", description: "Impossible travel", count: 1, record_ids: ["REC-1", "REC-2"],
      explanation: "Moved farther than possible.", instances: [{ entity_index: 0, from: { site_name: "Site A", time: "2026-10-01T09:00:00+05:30" }, to: { site_name: "Site B", time: "2026-10-01T09:30:00+05:30" }, distance_km: 410, delta_seconds: 1800, implied_speed_kmh: 820, record_ids: ["REC-1", "REC-2"] }] };
    const api = mockApi([{ match: /./, method: "POST", body: envelope({ findings: [finding], rules_evaluated: { "LA-01": "Impossible travel" }, rules_pending: {}, records_considered: 5, partial: false }, LOCATION_META) }]);
    const { container } = render(<AnomaliesScreen caseId="SAMPLE-CASE-001" fetchImpl={api.fetchImpl} />);
    fireEvent.click(screen.getByRole("button", { name: "Run anomaly checks" }));
    await screen.findByText("Moved farther than possible.");
    const table = container.querySelector("[data-section='instances-LA-01']") as HTMLElement;
    expect(table.textContent).toContain("410 km");
    expect(table.textContent).toContain("30 min");
    expect(table.textContent).toContain("820 km/h");
    expect(container.querySelector("[data-section='anomaly-summary']")?.textContent).not.toMatch(/movement check/); // none pending
  });
});

describe("Audit trail and chain of custody", () => {
  const EV = (id: string, type: string, extra = {}) => ({ event_id: id, event_kind: "audit", event_type: type, occurred_at: "2026-11-17T09:25:12.027060+00:00", source_module: "D2", actor: "investigator",
    effective_identity: "investigator", target: { type: "api_resource", id: "api:cdr:analytics:top-contacts" }, outcome: "success",
    correlation: { request_id: "req-1", decision_id: "dec-1", receipt_id: "rec-1" }, details: { view: "x" }, ...extra });

  it("counts the intake events of an import as the Imported step", () => {
    const intake = ["intake.received", "intake.hash_computed", "intake.stored"].map((type, i) => ({ event_id: `i${i}`, event_type: type, occurred_at: `2026-11-11T09:2${i}:00+00:00` }));
    const { container } = render(<LifecycleTimeline events={intake} />);
    expect(container.querySelector("[data-stage='imported']")?.getAttribute("data-recorded")).toBe("true");
    expect(container.querySelector("[data-stage='imported']")?.textContent).toContain("3");
  });

  it("names events and targets in words", () => {
    expect(eventName("file.received")).toBe("File received");
    expect(eventName("analytics.top_contacts")).toBe("Analytics: top contacts");
    expect(targetText({ type: "api_resource", id: "api:cdr:analytics:top-contacts" })).toBe("top contacts");
    expect(targetText({ type: "source_file", id: "9787fa0e-8672-45a4-8588-dd8285abbcf1" })).toBe("source file 9787fa0e");
    expect(targetText({ type: "case", id: "IN-UI-001" })).toBe("case IN-UI-001");
  });

  it("Audit trail: plain title, one short line, no second tab bar, a summary line and a table without raw codes or correlation fragments", async () => {
    const api = mockApi([{ match: /\/audit/, method: "GET", body: envelope([EV("e1", "analytics.top_contacts"), EV("e2", "location.viewed")], {}, { limit: 50, next_cursor: null }) }]);
    const { container } = render(<AuditScreen caseId="SAMPLE-CASE-001" fetchImpl={api.fetchImpl} />);
    await screen.findByText("Analytics: top contacts");
    expect(screen.getByRole("heading", { level: 2, name: "Audit trail" })).toBeTruthy();
    expect(container.querySelector("[data-section='audit-custody-tabs']")).toBeNull();
    expect(container.querySelector("[data-section='event-summary']")?.textContent).toMatch(/2 events · 2 kinds · 1 actor/);
    const heads = Array.from(container.querySelectorAll("th")).map((th) => th.textContent);
    expect(heads).toEqual(["When", "Event", "Who", "Target", "Outcome"]);
    expect(container.querySelector("tbody")?.textContent).not.toMatch(/analytics\.top_contacts|api:cdr|request req|\.027060/);
    // the raw values stay available: in the row title and in the details panel
    const row = container.querySelector("tbody tr") as HTMLElement;
    expect(row.querySelector("td[title]")?.getAttribute("title")).toContain("2026-11-17T09:25:12.027060+00:00");
    fireEvent.click(row);
    const detail = container.querySelector("[data-section='event-detail']") as HTMLElement;
    expect(detail.textContent).toContain("2026-11-17T09:25:12.027060+00:00");
    expect(detail.textContent).toContain("analytics.top_contacts");
    expect(detail.textContent).toContain("dec-1");
    expect(detail.textContent).toContain("rec-1");
    // the long development-store text is under "About this record"; "Target type / Target id" are under "More filters"
    expect(container.querySelector("details[data-section='about-record']")?.textContent).toContain("synthetic development store");
    expect(container.querySelector("p.notice[data-notice='store-source']")?.closest("details")).not.toBeNull();
    const more = container.querySelector("details[data-section='more-filters']") as HTMLDetailsElement;
    expect(more.open).toBe(false);
    expect(more.contains(screen.getByLabelText("Target type"))).toBe(true);
    // the event type box suggests the types that were returned
    const list = document.getElementById(screen.getByLabelText("Event type").getAttribute("list") ?? "none");
    expect([...(list?.querySelectorAll("option") ?? [])].map((o) => o.getAttribute("value"))).toEqual(["analytics.top_contacts", "location.viewed"]);
  });

  it("Chain of custody: plain title, a one-line status when complete, the full warning when not", async () => {
    const custody = (complete: boolean, missing: string[]) => mockApi([
      { match: /\/custody/, method: "GET", body: envelope([EV("c1", "file.received", { event_kind: "custody" })], { completeness: { complete_page: complete, missing_steps: missing, notice: "Only recorded events are shown." } }, { limit: 100, next_cursor: null }) },
      { match: /\/audit/, method: "GET", body: envelope([], {}, { limit: 200, next_cursor: null }) },
    ]);
    let r = render(<CustodyScreen caseId="SAMPLE-CASE-001" fetchImpl={custody(true, []).fetchImpl} />);
    await screen.findByText("File received");
    expect(screen.getByRole("heading", { level: 2, name: "Chain of custody" })).toBeTruthy();
    const ok = r.container.querySelector("[data-section='completeness']") as HTMLElement;
    expect(ok.className).toContain("completeness-ok");
    expect(ok.querySelector("h3")).toBeNull();
    expect(ok.textContent).toMatch(/^Complete: all matching custody events are listed and no missing step is reported/);
    expect(r.container.querySelector("[data-section='about-record']")?.textContent).toContain("Only recorded events are shown.");
    cleanup();
    r = render(<CustodyScreen caseId="SAMPLE-CASE-001" fetchImpl={custody(false, ["file.scanned"]).fetchImpl} />);
    await screen.findByText("File received");
    const warn = r.container.querySelector("[data-section='completeness']") as HTMLElement;
    expect(warn.className).toContain("completeness-warning");
    expect(warn.textContent).toContain("INCOMPLETE PAGE");
    expect(warn.textContent).toContain("MISSING steps");
  });
});

describe("Reports page (location reports)", () => {
  const REPORT = {
    report_id: "33333333-4444-4555-8666-777777777777", format: "pdf", status: "final", created_at: "2026-11-17T15:39:35.473930+00:00",
    content_sha256: "f9ecc9542b8d79486492069ed008f99f0e357f6a4d021a8dcd7f0fd89b675b08", size_bytes: 348376, certified: false,
  };

  it("formats file sizes", () => {
    expect(fileSize(348376)).toBe("340 KB");
    expect(fileSize(900)).toBe("900 B");
    expect(fileSize(2 * 1024 * 1024)).toBe("2.0 MB");
    expect(fileSize(null)).toBe("–");
  });

  it("one notice, no jump tabs, no empty preview box; create form with plain format, picker, 12-month period and folded options", async () => {
    const api = mockApi([{ match: /\/reports$/, method: "GET", body: envelope([]) }]);
    const { container } = render(<ReportsScreen caseId="SAMPLE-CASE-001" fetchImpl={api.fetchImpl} />);
    await screen.findByText("No reports have been created for this case.");
    expect(screen.getByRole("heading", { level: 2, name: "Reports" })).toBeTruthy();
    expect(container.querySelectorAll(".notice")).toHaveLength(1);
    expect(container.querySelector("[data-notice='not-certified']")?.textContent).toMatch(/NOT CERTIFIED.*not proof/);
    expect(container.querySelector(".jump-tabs")).toBeNull();
    expect(container.querySelector(".report-preview")).toBeNull();
    expect(screen.getByRole("option", { name: "PDF – to read or print" })).toBeTruthy();
    expect(screen.getByRole("option", { name: "Excel – to analyse" })).toBeTruthy();
    expect((screen.getByLabelText("From") as HTMLInputElement).value).toMatch(/^\d{4}-\d{2}-\d{2}T/);
    const more = container.querySelector("details[data-section='more-options']") as HTMLDetailsElement;
    expect(more.open).toBe(false);
    expect(more.contains(screen.getByLabelText("Title (optional)"))).toBe(true);
    expect(more.contains(screen.getByLabelText(/Co-location window/))).toBe(true);
  });

  it("history: readable date, size and chips; short hash with the full value one click away; the preview opens only on request", async () => {
    const api = mockApi([{ match: /\/reports$/, method: "GET", body: envelope([REPORT]) }]);
    const { container } = render(<ReportsScreen caseId="SAMPLE-CASE-001" fetchImpl={api.fetchImpl} />);
    await screen.findByText("340 KB");
    const row = container.querySelector("tbody tr") as HTMLElement;
    expect(row.textContent).toMatch(/17 Nov 2026, \d{2}:\d{2}/);
    expect(row.textContent).not.toMatch(/473930|348376/);
    expect(row.textContent).toContain("Final");
    expect(screen.getByText("Not certified")).toBeTruthy();
    const hash = row.querySelector("details.hash-fold") as HTMLDetailsElement;
    expect(hash.open).toBe(false);
    expect(hash.querySelector("summary")?.textContent).toBe("f9ecc9542b8d…");
    expect(hash.textContent).toContain(REPORT.content_sha256); // the full value stays in the page
    expect(Array.from(container.querySelectorAll("th")).map((th) => th.textContent)).toEqual(["Created", "Format", "Status", "Size", "SHA-256", "Integrity", "Actions"]);
    expect(screen.getByRole("button", { name: "Export with justification…" })).toBeTruthy();
    expect(container.querySelector(".report-preview")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Preview" }));
    expect(container.querySelector(".report-preview")).not.toBeNull();
    expect(container.querySelector(".report-workspace.has-preview")).not.toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Close preview" }));
    expect(container.querySelector(".report-preview")).toBeNull();
  });
});
