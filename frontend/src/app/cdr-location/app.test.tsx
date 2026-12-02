import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

vi.mock("maplibre-gl", () => ({
  Map: class {
    on() {
      return this;
    }
    remove() {}
  },
  setWorkerUrl: vi.fn(),
}));

import type { FetchLike } from "../../api/cdr-location/client";
import { productionSession } from "../../auth/cdr-location/session";
import { App } from "./App";
import { ErrorBoundary } from "./ErrorBoundary";

afterEach(cleanup);

const offline: FetchLike = async () => {
  throw new TypeError("offline");
};

describe("App shell", () => {
  it("home in production: unavailable session, explicit data-mode state, no login UI", async () => {
    const { container } = render(
      <App session={productionSession} pathname="/" fetchImpl={offline} />,
    );
    expect(screen.getByText(/Session unavailable/)).toBeTruthy();
    expect(await screen.findByText("Data mode unknown – API unavailable")).toBeTruthy();
    expect(container.querySelectorAll("form, input[type='password']").length).toBe(0);
  });

  it("case overview shows the case, both notices and an unavailable operation", () => {
    const { container } = render(
      <App session={productionSession} pathname="/cases/SAMPLE-CASE-001" fetchImpl={offline} />,
    );
    expect(screen.getByText("Case workspace – case SAMPLE-CASE-001")).toBeTruthy();
    expect(container.querySelector("[data-notice='approximate-location']")).not.toBeNull();
    expect(container.querySelector("[data-notice='indicator']")).not.toBeNull();
    // The always-unavailable placeholder is replaced by a link; the server decides (C-15 / DR-21 PROPOSED).
    expect(container.querySelector(".operation-unavailable")).toBeNull();
    const link = container.querySelector("[data-section='report-link'] a");
    expect(link?.getAttribute("href")).toBe("/cases/SAMPLE-CASE-001/reports");
    expect(container.querySelector("[data-section='report-link']")?.textContent).toContain("decided by the server");
    expect(container.querySelector("[data-section='report-link']")?.textContent).toContain("decided by the server when you submit");
    // The only buttons are the shared-navigation links (no action button on the landing page).
    expect(Array.from(container.querySelectorAll("button")).every((b) => b.hasAttribute("data-shell-link"))).toBe(true);
    // One unified dashboard: every panel is present.
    for (const p of ["map", "summary", "import", "graph", "timeline", "audit", "report"]) expect(container.querySelector(`[data-panel='${p}']`)).not.toBeNull();
  });

  it("case map route renders the map shell", () => {
    const { container } = render(
      <App session={productionSession} pathname="/cases/SAMPLE-CASE-001/map" fetchImpl={offline} />,
    );
    expect(container.querySelector(".map-shell")).not.toBeNull();
  });

  it("unknown routes show not found", () => {
    render(<App session={productionSession} pathname="/cases/a..b" fetchImpl={offline} />);
    expect(screen.getByText("Page not found.")).toBeTruthy();
  });
});

describe("ErrorBoundary", () => {
  it("shows a generic message without error details", () => {
    const spy = vi.spyOn(console, "error").mockImplementation(() => undefined);
    function Broken(): never {
      throw new Error("secret detail 9000100000");
    }
    const { container } = render(
      <ErrorBoundary>
        <Broken />
      </ErrorBoundary>,
    );
    expect(container.textContent).toContain("Something went wrong");
    expect(container.textContent).not.toContain("9000100000");
    expect(container.textContent).not.toContain("secret detail");
    spy.mockRestore();
  });
});
