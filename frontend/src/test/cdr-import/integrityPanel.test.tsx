import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

function json(body: unknown, status = 200) {
  return new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json" } });
}

const SHA = "a".repeat(64);
const FILE = {
  source_file_id: "f1", import_id: "i1", case_id: "C1", original_filename: "calls.csv", file_format: "csv",
  declared_media_type: null, detected_media_type: null, size_bytes: 2048, sha256: SHA, status: "completed",
  received_at: "2026-11-10T10:00:00Z", received_by: "investigator", total_rows: 7, accepted_rows: 5, rejected_rows: 1,
  duplicate_rows: 1, duplicate_of_file_id: null, error_code: null, error_message: null,
  processing_started_at: null, processing_completed_at: null,
};
const event = (n: number, type: string, at: string, details: Record<string, unknown> = {}) =>
  ({ sequence_number: n, event_type: type, occurred_at: at, actor_type: "system", sha256_observed: SHA, details });

describe("Evidence panel: integrity (API mode)", () => {
  const fetchMock = vi.fn();
  let events: unknown[] = [];
  let verifyReply: () => Response = () => json({});

  beforeEach(() => {
    vi.stubEnv("VITE_DEMO_MODE", "false");
    vi.stubEnv("VITE_API_BASE_URL", "http://api.test");
    vi.stubGlobal("fetch", fetchMock);
    vi.resetModules();
    events = [event(1, "received", "2026-11-10T10:00:00Z"), event(2, "stored", "2026-11-10T10:00:01Z")];
    fetchMock.mockImplementation(async (url: string, init?: RequestInit) => {
      if (url.endsWith("/custody-events")) return json({ source_file_id: "f1", chain_valid: true, events });
      if (url.endsWith("/verify-integrity") && init?.method === "POST") {
        const reply = verifyReply();
        if (reply.ok) events = [...events, event(events.length + 1, "integrity_verified", "2026-11-17T15:00:00Z", { trigger: "on_demand", expected_sha256: SHA })];
        return reply;
      }
      return json({});
    });
  });
  afterEach(() => { vi.unstubAllEnvs(); vi.unstubAllGlobals(); fetchMock.mockReset(); });

  async function renderPanel() {
    const { EvidencePanel } = await import("../../components/cdr-import/ui");
    render(<EvidencePanel file={FILE as never} />);
    await screen.findByText("Chain of custody");
  }

  it("says 'Not checked yet' when the custody chain has no integrity event", async () => {
    await renderPanel();
    expect(await screen.findByText("Not checked yet")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Verify integrity" })).toBeEnabled();
  });

  it("shows the last check recorded in the custody chain", async () => {
    events = [...events, event(5, "integrity_verified", "2026-11-17T14:11:37Z")];
    await renderPanel();
    expect(await screen.findByText(/Intact · last checked/)).toBeInTheDocument();
    events = [...events, event(6, "integrity_failed", "2026-11-17T16:00:00Z")];
  });

  it("verifies on request: POST to the file's verify-integrity endpoint, then 'Intact · checked just now' and a refreshed chain", async () => {
    const user = userEvent.setup();
    verifyReply = () => json({ source_file_id: "f1", intact: true, expected_sha256: SHA, observed_sha256: SHA, verified_at: "2026-11-17T15:00:00Z", custody_sequence_number: 3 });
    await renderPanel();
    await user.click(await screen.findByRole("button", { name: "Verify integrity" }));
    expect(await screen.findByText(/Intact · checked just now/)).toBeInTheDocument();
    const post = fetchMock.mock.calls.find(([u, i]) => String(u).endsWith("/source-files/f1/verify-integrity") && i?.method === "POST");
    expect(post).toBeTruthy();
    await waitFor(() => expect(screen.getByText(/Verified · 3 events/)).toBeInTheDocument());  // the chain was reloaded
  });

  it("a mismatch is shown as CHANGED with the recorded and observed hashes", async () => {
    const user = userEvent.setup();
    verifyReply = () => json({ source_file_id: "f1", intact: false, expected_sha256: SHA, observed_sha256: "b".repeat(64), verified_at: "2026-11-17T15:00:00Z", custody_sequence_number: 3 });
    await renderPanel();
    await user.click(await screen.findByRole("button", { name: "Verify integrity" }));
    expect(await screen.findByText(/CHANGED – the stored file no longer matches/)).toBeInTheDocument();
    expect(screen.getByTestId("integrity-hashes")).toHaveTextContent("b".repeat(64));
  });

  it("a busy file gives a plain message instead of an error code", async () => {
    const user = userEvent.setup();
    verifyReply = () => json({ detail: { code: "FILE_BUSY", message: "busy" } }, 409);
    await renderPanel();
    await user.click(await screen.findByRole("button", { name: "Verify integrity" }));
    expect(await screen.findByText("The file is being processed. Try again in a moment.")).toBeInTheDocument();
  });
});
