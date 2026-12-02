import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import type { FetchLike } from "../../api/cdr-location/client";
import { DataModeBanner } from "./DataModeBanner";
import { MaskedIdentifier, looksMasked } from "./MaskedIdentifier";
import { OperationGate } from "./OperationGate";
import { SessionStatus } from "./SessionStatus";

afterEach(cleanup);

describe("OperationGate", () => {
  it("never renders its children and exposes nothing executable", () => {
    const onClick = vi.fn();
    const { container } = render(
      <OperationGate operation="Export report">
        <button onClick={onClick}>Export now</button>
      </OperationGate>,
    );
    expect(screen.queryByText("Export now")).toBeNull();
    expect(container.querySelectorAll("button, a, input, [tabindex]").length).toBe(0);
    const gate = container.querySelector(".operation-gate");
    expect(gate?.getAttribute("aria-disabled")).toBe("true");
    expect(gate?.textContent).toContain("unavailable");
    expect(onClick).not.toHaveBeenCalled();
  });
});

describe("MaskedIdentifier", () => {
  it.each(["98XXXXX123", "90XXXXXX01", "00XXXXXXXXXXX01"])("shows backend-masked %s", (v) => {
    render(<MaskedIdentifier value={v} kind="msisdn" />);
    expect(screen.getByText(v)).toBeTruthy();
  });

  it.each(["9000100000", "001000000000010", "", "98XXXX1234567"])(
    "hides a value that does not look masked: %s",
    (v) => {
      const { container } = render(<MaskedIdentifier value={v} kind="msisdn" />);
      expect(container.textContent).toBe("[hidden]");
      expect(looksMasked(v)).toBe(false);
    },
  );
});

describe("SessionStatus", () => {
  it("shows the unavailable production session without any login control", () => {
    const { container } = render(
      <SessionStatus
        session={{ kind: "unavailable", reason: "platform-session-contract-pending" }}
      />,
    );
    expect(container.textContent).toContain("Session unavailable");
    expect(container.querySelectorAll("form, input, button").length).toBe(0);
  });

  it("labels the development mock as not authenticated", () => {
    render(<SessionStatus session={{ kind: "dev-mock", label: "MOCK – not authenticated" }} />);
    expect(screen.getByText("MOCK – not authenticated")).toBeTruthy();
  });
});

describe("DataModeBanner", () => {
  it.each([
    [{ "X-D3-Data-Mode": "SAMPLE-D3-v1" }, 200, "DEV-ONLY sign-in – development environment, synthetic demonstration data"],
    [{}, 200, "Data mode not reported by the API"],
    [{ "X-D3-Data-Mode": "other" }, 200, "Data mode unknown"],
    [{}, 503, "Data mode unknown – API unavailable"],
  ])("headers %j status %s", async (headers, status, text) => {
    const fetchImpl: FetchLike = async () => new Response("{}", { status, headers });
    render(<DataModeBanner fetchImpl={fetchImpl} />);
    expect(await screen.findByText(text)).toBeTruthy();
  });

  it("starts in an explicit checking state", () => {
    const pending: FetchLike = () => new Promise(() => undefined);
    render(<DataModeBanner fetchImpl={pending} />);
    expect(screen.getByText("Checking data mode…")).toBeTruthy();
  });
});
