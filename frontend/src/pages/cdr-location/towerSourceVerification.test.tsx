import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";

import { envelope, errorBody, mockApi, type MockRoute } from "../../test/cdr-location/mockApi";
import { TowersScreen } from "./TowersScreen";

const SHA = "ab".repeat(32);

afterEach(() => {
  cleanup();
  window.localStorage.clear();
  window.sessionStorage.clear();
});

describe("D3-13 tower source file verification", () => {
  const BATCH_ID = "11111111-2222-4333-8444-555555555555";
  const BATCH = { batch_id: BATCH_ID, status: "completed", validate_only: false, counts: { total: 1 } };
  const SOURCE = /\/towers\/imports\/[^/]+\/source-verifications$/;
  const base = (extra: MockRoute[]): MockRoute[] => [
    ...extra,
    { match: /^\/api\/cdr\/towers\/imports\?/, method: "GET", body: envelope([BATCH], {}, { limit: 20, next_cursor: null }) },
    { match: /^\/api\/cdr\/towers\/imports\/[^/]+\/errors$/, method: "GET", body: envelope([]) },
    { match: /^\/api\/cdr\/towers\/imports\/[^/?]+$/, method: "GET", body: envelope(BATCH) },
    { match: /^\/api\/cdr\/towers\?/, method: "GET", body: envelope([], {}, { limit: 50, next_cursor: null }) },
  ];

  it("verifies the source file and reloads the history", async () => {
    const check = { verification_id: "v1", result: "pass", reason: null, expected_sha256: SHA, observed_sha256: SHA, verified_by: "SAMPLE-D3-v1-user-02", verified_at: "2026-11-08T12:00:00+00:00" };
    const api = mockApi(
      base([
        { match: SOURCE, method: "POST", status: 201, body: envelope(check) },
        { match: SOURCE, method: "GET", body: envelope([check]) },
      ]),
    );
    const { container } = render(<TowersScreen fetchImpl={api.fetchImpl} />);
    fireEvent.click(await screen.findByRole("button", { name: "Open batch" }));
    fireEvent.click(await screen.findByRole("button", { name: "Verify source file" }));
    await waitFor(() => expect(container.querySelector("[data-source-result='pass']")).not.toBeNull());
    expect(await screen.findByText("SAMPLE-D3-v1-user-02")).toBeTruthy();
    const post = api.calls.find((c) => c.method === "POST");
    expect(post?.url).toBe(`/api/cdr/towers/imports/${BATCH_ID}/source-verifications`);
  });

  it("the uploader (or a user without tower.verify) sees the fixed 403 message", async () => {
    const api = mockApi(base([{ match: SOURCE, method: "POST", status: 403, body: errorBody("FORBIDDEN") }]));
    render(<TowersScreen fetchImpl={api.fetchImpl} />);
    fireEvent.click(await screen.findByRole("button", { name: "Open batch" }));
    fireEvent.click(await screen.findByRole("button", { name: "Verify source file" }));
    expect(await screen.findByText("Not permitted.")).toBeTruthy();
  });

  it("history on request, with an empty state", async () => {
    const api = mockApi(base([{ match: SOURCE, method: "GET", body: envelope([]) }]));
    render(<TowersScreen fetchImpl={api.fetchImpl} />);
    fireEvent.click(await screen.findByRole("button", { name: "Open batch" }));
    expect(api.calls.some((c) => SOURCE.test(c.url))).toBe(false);
    fireEvent.click(await screen.findByRole("button", { name: "Verification history" }));
    expect(await screen.findByText("No source file verifications recorded.")).toBeTruthy();
  });
});
