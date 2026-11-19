import { existsSync, readFileSync } from "node:fs";
import { dirname, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import { describe, expect, it } from "vitest";

const ROOT = resolve(dirname(fileURLToPath(import.meta.url)), "..", "..", "..");
const SOURCE = join(ROOT, "d3-location-investigation", "integration", "frontend", "shell");
const FRONTENDS = { d1: "CDR-Analysis-Developer1/frontend", d2: "CDR_Investigation_System/frontend", d3: "d3-location-investigation/frontend" };
const FILES = ["cdr-workspace-shell.js", "cdr-workspace-shell.css"];
const present = existsSync(SOURCE);

describe.skipIf(!present)("shared workspace shell (D1, D2, D3)", () => {
  for (const [app, dir] of Object.entries(FRONTENDS)) {
    it(`${app}: public copies equal the source and index.html loads them as static assets`, () => {
      for (const name of FILES) {
        expect(readFileSync(join(ROOT, dir, "public", name), "utf8")).toBe(readFileSync(join(SOURCE, name), "utf8"));
      }
      const html = readFileSync(join(ROOT, dir, "index.html"), "utf8");
      expect(html).toContain(`<meta name="cdr-app" content="${app}" />`);
      expect(html).toContain('<link rel="stylesheet" href="/cdr-workspace-shell.css" />');
      expect(html).toContain('<script src="/cdr-workspace-shell.js" defer></script>');
    });
  }

  it("is CSP-safe (no injected <style>, no inline style attribute) and shows no DEV-ONLY badge or user chip in the header", () => {
    const js = readFileSync(join(SOURCE, "cdr-workspace-shell.js"), "utf8");
    expect(js).not.toMatch(/createElement\(\s*["']style|el\(\s*["']style/);
    expect(js).not.toMatch(/\sstyle\s*=\s*["']/);
    expect(js).not.toMatch(/DEV-ONLY (identity|sign-in)/); // header badge and user chip removed on purpose (owner request 2026-11-17)
    expect(js).not.toContain("Case investigator");
    expect(js).toContain('meta[name="cdr-app"]');
  });

  it("Import & Evidence has three tabs; wizard steps and per-import pages are not tabs of their own", () => {
    const js = readFileSync(join(SOURCE, "cdr-workspace-shell.js"), "utf8");
    const block = js.slice(js.indexOf('id: "import"'), js.indexOf('id: "search"'));
    expect([...block.matchAll(/label: "([^"]+)"/g)].map((m) => m[1])).toEqual([
      "Import & Evidence",
      "New import",
      "Import history",
      "Evidence verification",
    ]);
    for (const gone of ["Import wizard", "Field mapping", "Import progress", "Validation errors"]) expect(block).not.toContain(`label: "${gone}"`);
    expect(block).toContain("focus:"); // wizard steps show only an exit link
    expect(block).toContain("detail:"); // Back only on an import's detail pages
  });

  it("the result page of an import just made stays under New import; opened from history it belongs to Import history", () => {
    const js = readFileSync(join(SOURCE, "cdr-workspace-shell.js"), "utf8");
    const block = js.slice(js.indexOf('id: "import"'), js.indexOf('id: "search"'));
    const lines = block.split("\n");
    const newImport = lines.find((l) => l.includes('label: "New import"')) ?? "";
    const history = lines.find((l) => l.includes('label: "Import history"')) ?? "";
    expect(newImport).toContain("wizardRe:");  // the progress page is claimed by New import ...
    expect(newImport).toContain("progress");
    expect(js).toContain("function fromWizard()");  // ... only when the router state says the user came from the wizard
    expect(js).toContain('"processError" in st.usr');
    expect(history).not.toContain("wizardRe");  // Import history still owns /imports/** otherwise
    expect(history).toContain("imports");
  });

  it("shows no Back button and no breadcrumb on top-level pages", () => {
    const js = readFileSync(join(SOURCE, "cdr-workspace-shell.js"), "utf8");
    expect(js).toContain("sub.detail");
    expect(js).not.toContain("Breadcrumb");
  });

  it("only hides the app chrome while the shell is active (body.cdr-shell)", () => {
    const css = readFileSync(join(SOURCE, "cdr-workspace-shell.css"), "utf8");
    for (const line of css.split("\n").filter((l) => /#root \.(sidebar|topbar|app-shell|main|content)/.test(l))) {
      expect(line.startsWith("body.cdr-shell")).toBe(true);
    }
  });
});
