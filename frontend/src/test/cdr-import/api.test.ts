import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { parseCsv } from "../../lib/cdr-import/csvPreview";

type Service = typeof import("../../api/cdr-import/importsService");
type Client = typeof import("../../api/cdr-import/apiClient");

function json(body: unknown, status = 200, headers: Record<string, string> = {}) {
  return new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json", ...headers } });
}

describe("API mode", () => {
  let service: Service;
  let client: Client;
  const fetchMock = vi.fn();

  beforeEach(async () => {
    vi.stubEnv("VITE_API_BASE_URL", "http://api.test/api/v1/");
    vi.stubEnv("VITE_API_TOKEN", "dev-token");
    vi.stubEnv("VITE_DEMO_MODE", "false");
    vi.stubGlobal("fetch", fetchMock);
    vi.resetModules();
    service = await import("../../api/cdr-import/importsService");
    client = await import("../../api/cdr-import/apiClient");
  });

  afterEach(() => {
    vi.unstubAllEnvs();
    vi.unstubAllGlobals();
    fetchMock.mockReset();
  });

  it("is not in demo mode and sends the bearer token to the configured base URL", async () => {
    expect(service.IS_DEMO_DATA).toBe(false);
    fetchMock.mockResolvedValue(json({ subject: "alice", authenticated: true, all_cases: false, case_ids: ["C1"], roles: [] }));
    expect((await service.getMe()).case_ids).toEqual(["C1"]);
    const [url, init] = fetchMock.mock.calls[0];
    expect(url).toBe("http://api.test/api/v1/auth/me");
    expect(new Headers(init.headers).get("Authorization")).toBe("Bearer dev-token");
  });

  it("uploads multipart with case, files and process=false, then processes with options", async () => {
    fetchMock.mockResolvedValueOnce(json({ import_id: "i-1", files: [] }, 201));
    fetchMock.mockResolvedValueOnce(json({ import_id: "i-1", status: "completed", files: [] }));
    const file = new File(["a,b\n"], "calls.csv", { type: "text/csv" });
    await service.uploadFiles("C1", [file]);
    const form = fetchMock.mock.calls[0][1].body as FormData;
    expect(fetchMock.mock.calls[0][0]).toBe("http://api.test/api/v1/imports");
    expect(form.get("case_id")).toBe("C1");
    expect(form.get("process")).toBe("false");
    expect((form.getAll("files")[0] as File).name).toBe("calls.csv");

    await service.processImport("i-1", { csv_delimiter: ";", field_mapping: { a_party: "Caller" } });
    const [url, init] = fetchMock.mock.calls[1];
    expect(url).toBe("http://api.test/api/v1/imports/i-1/process?background=true");
    expect(JSON.parse(init.body)).toEqual({ csv_delimiter: ";", field_mapping: { a_party: "Caller" } });
    expect(new Headers(init.headers).get("Content-Type")).toBe("application/json");
  });

  it("previews a preserved source file with a corrected mapping (retry flow)", async () => {
    fetchMock.mockResolvedValue(json({ columns: ["Caller ID"], rows: [] }));
    await service.previewSourceFile("sf-1", { encoding: "utf-8", field_mapping: { a_party: "Caller ID" } });
    const [url, init] = fetchMock.mock.calls[0];
    expect(url).toBe("http://api.test/api/v1/source-files/sf-1/preview?max_rows=20");
    expect(init.method).toBe("POST");
    expect(JSON.parse(init.body)).toEqual({ encoding: "utf-8", field_mapping: { a_party: "Caller ID" } });
  });

  it("turns backend error bodies and network failures into readable ApiErrors", async () => {
    fetchMock.mockResolvedValueOnce(json(
      { detail: { code: "UNSUPPORTED_FILE_TYPE", message: "Allowed file types: csv.", filename: "x.exe" } }, 415,
      { "x-request-id": "req-9" }));
    await expect(service.uploadFiles("C1", [new File(["x"], "x.exe")])).rejects.toMatchObject({
      status: 415, code: "UNSUPPORTED_FILE_TYPE", message: "Allowed file types: csv. (x.exe)", requestId: "req-9",
    });
    fetchMock.mockResolvedValueOnce(json({ detail: [{ loc: ["body", "case_id"], msg: "Field required" }] }, 422));
    await expect(service.getImportOptions()).rejects.toMatchObject({ code: "VALIDATION_ERROR", message: "case_id: Field required" });
    fetchMock.mockRejectedValueOnce(new TypeError("Failed to fetch"));
    const error = await service.getImportOptions().catch((e) => e);
    expect(error).toBeInstanceOf(client.ApiError);
    expect(error.code).toBe("NETWORK_ERROR");
  });

  it("returns null for unknown imports and pages through all errors", async () => {
    fetchMock.mockResolvedValueOnce(json({ detail: { code: "NOT_FOUND", message: "Import not found." } }, 404));
    expect(await service.getImport("missing")).toBeNull();
    const issue = (n: number) => ({ id: `e${n}` });
    fetchMock.mockResolvedValueOnce(json({ items: Array.from({ length: 500 }, (_, i) => issue(i)), total: 501, limit: 500, offset: 0 }));
    fetchMock.mockResolvedValueOnce(json({ items: [issue(500)], total: 501, limit: 500, offset: 500 }));
    expect(await service.listValidationIssues("i-1")).toHaveLength(501);
    expect(fetchMock.mock.calls[2][0]).toContain("offset=500");
  });

  it("sends operator and format override with the upload, and previews via the backend", async () => {
    fetchMock.mockResolvedValueOnce(json({ import_id: "i-2", files: [] }, 201));
    await service.uploadFiles("C1", [new File(["a"], "x.dat")], { operator: " Op A ", format: "csv" });
    let form = fetchMock.mock.calls[0][1].body as FormData;
    expect([form.get("operator"), form.get("format")]).toEqual(["Op A", "csv"]);

    fetchMock.mockResolvedValueOnce(json({ import_id: "i-3", files: [] }, 201));
    await service.uploadFiles("C1", [new File(["a"], "x.csv")], { format: "auto" });
    form = fetchMock.mock.calls[1][1].body as FormData;
    expect(form.get("format")).toBeNull();

    fetchMock.mockResolvedValueOnce(json({ rows: [], columns: [] }));
    await service.previewFile("C1", new File(["a"], "x.csv"), "auto",
                              { source_timezone: "Asia/Kathmandu", field_mapping: { imei: null } }, 15);
    const [url, init] = fetchMock.mock.calls[2];
    expect(url).toBe("http://api.test/api/v1/imports/preview");
    const preview = init.body as FormData;
    expect(JSON.parse(preview.get("options") as string)).toEqual(
      { source_timezone: "Asia/Kathmandu", field_mapping: { imei: null } });
    expect(preview.get("max_rows")).toBe("15");
  });

  it("sends per-file operators in upload order and processes a single file", async () => {
    fetchMock.mockResolvedValueOnce(json({ import_id: "i-4", files: [] }, 201));
    await service.uploadFiles("C1", [new File(["a"], "a.csv"), new File(["b"], "b.csv")],
                              { operator: "Default", fileOperators: ["Op A", ""] });
    const form = fetchMock.mock.calls[0][1].body as FormData;
    expect(form.getAll("file_operators")).toEqual(["Op A", ""]);
    fetchMock.mockResolvedValueOnce(json({ source_file_id: "f-1", status: "completed" }));
    await service.processSourceFile("f-1", { field_mapping: { a_party: "Caller" } });
    expect(fetchMock.mock.calls[1][0]).toBe("http://api.test/api/v1/source-files/f-1/process?background=true");
  });

  it("downloads the server-side error export with auth", async () => {
    fetchMock.mockResolvedValueOnce(new Response("a,b", { status: 200, headers: { "content-type": "text/csv" } }));
    const blob = await service.exportValidationIssues("i-1", { severity: "error" });
    expect(blob.size).toBe(3);
    const [url, init] = fetchMock.mock.calls[0];
    expect(url).toBe("http://api.test/api/v1/imports/i-1/errors/export?severity=error");
    expect(new Headers(init.headers).get("Authorization")).toBe("Bearer dev-token");
  });

  it("previews the first selected CSV locally and skips non-CSV files", async () => {
    const csv = new File(["﻿record_id,a_party\nR1,\"111, 2\"\nR2,333\n"], "calls.csv");
    const preview = await service.getSourcePreview([new File(["PK"], "a.xlsx"), csv], ",", "");
    expect(preview).toEqual({ fileName: "calls.csv", columns: ["record_id", "a_party"],
                              rows: [["R1", "111, 2"], ["R2", "333"]] });
    expect(await service.getSourcePreview([new File(["PK"], "a.xlsx")], ",", "")).toBeNull();
  });
});

describe("CSV preview parser", () => {
  it("handles quotes, escaped quotes, CRLF, custom delimiters and row limits", () => {
    expect(parseCsv('a;b\r\n"x;1";"say ""hi"""\r\n', ";")).toEqual({ header: ["a", "b"], rows: [["x;1", 'say "hi"']] });
    const many = ["h", ...Array.from({ length: 20 }, (_, i) => String(i))].join("\n");
    expect(parseCsv(many, ",", 10).rows).toHaveLength(10);
  });
});
