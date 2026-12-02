import { afterEach, describe, expect, it, vi } from "vitest";

import { sharedCase } from "../../lib/cdr-import/sharedCase";

afterEach(() => vi.restoreAllMocks());

describe("shared case cookie", () => {
  it("is read wherever it stands in the cookie string (not only when it is first)", () => {
    const cookies = (value: string) => vi.spyOn(document, "cookie", "get").mockReturnValue(value);
    cookies("cdr_it_case=CASE-A");
    expect(sharedCase()).toBe("CASE-A");
    cookies("cdr_it_user=investigator; other=1; cdr_it_case=S6B-SYNTH-003");
    expect(sharedCase()).toBe("S6B-SYNTH-003");
    cookies("cdr_it_user=investigator");
    expect(sharedCase()).toBe("");
  });
});
