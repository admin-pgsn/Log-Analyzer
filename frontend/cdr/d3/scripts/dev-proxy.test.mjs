import { describe, expect, it } from "vitest";

import { apiProxyTarget } from "./dev-proxy.mjs";

describe("apiProxyTarget (dev server only)", () => {
  it("defaults to the local API on port 8000", () => {
    expect(apiProxyTarget({})).toBe("http://127.0.0.1:8000");
    expect(apiProxyTarget({ D3_API_PORT: "" })).toBe("http://127.0.0.1:8000");
  });

  it("accepts another local port and always targets 127.0.0.1", () => {
    expect(apiProxyTarget({ D3_API_PORT: "8001" })).toBe("http://127.0.0.1:8001");
  });

  it.each(["80", "1024", "70000", "8001x", "example.org:80", "-1"])("refuses %s", (value) => {
    expect(() => apiProxyTarget({ D3_API_PORT: value })).toThrow(/D3_API_PORT/);
  });
});
