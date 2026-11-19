// @vitest-environment node
import { describe, expect, it } from "vitest";

import { loadNginxHeaders, NginxHeaderError, parseNginxHeaders } from "./nginx-headers.mjs";

describe("nginx security headers (read-only source of truth)", () => {
  it("reads the existing snippet with the exact CSP", () => {
    const headers = loadNginxHeaders();
    const csp = headers.get("content-security-policy").value;
    expect(csp).toContain("default-src 'self'");
    expect(csp).toContain("style-src 'self'");
    expect(csp).toContain("worker-src 'self' blob:");
    expect(csp).not.toContain("unsafe-inline");
    expect(csp).not.toContain("unsafe-eval");
    expect(headers.get("x-content-type-options").value).toBe("nosniff");
  });

  it.each([
    ["missing CSP", 'add_header X-Frame-Options "DENY" always;'],
    ["unquoted value", "add_header Content-Security-Policy default-src always;"],
    ["missing always", 'add_header Content-Security-Policy "default-src \'self\'";'],
    [
      "duplicate header",
      'add_header Content-Security-Policy "a" always;\nadd_header Content-Security-Policy "b" always;',
    ],
    ["unknown directive", 'add_header Content-Security-Policy "a" always;\nproxy_pass x;'],
  ])("refuses %s", (_label, text) => {
    expect(() => parseNginxHeaders(text)).toThrow(NginxHeaderError);
  });
});
