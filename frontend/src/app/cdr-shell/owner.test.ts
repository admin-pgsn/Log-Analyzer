import { describe, expect, it } from "vitest";

import { pageOwner } from "./owner";

describe("pageOwner (same rule as the host's page_owner)", () => {
  it.each([
    ["/upload", "import"], ["/import/settings", "import"], ["/imports", "import"], ["/imports/abc/errors", "import"],
    ["/cases/KH-1/map", "location"], ["/cases/KH-1", "location"], ["/towers", "location"], ["/towers/x/history", "location"],
    ["/", "search"], ["/search", "search"], ["/graph", "search"], ["/report", "search"], ["/anomalies", "search"],
  ])("%s -> %s", (path, owner) => {
    expect(pageOwner(path)).toBe(owner);
  });

  it("does not take a longer word for a page of another module", () => {
    expect(pageOwner("/uploads-archive")).toBe("search");
    expect(pageOwner("/casesheet")).toBe("search");
    expect(pageOwner("/towers-and-more")).toBe("search");
  });
});
