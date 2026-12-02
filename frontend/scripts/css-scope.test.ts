import { describe, expect, it } from "vitest";

import { cssScope, scopeSelector } from "./css-scope";

describe("scopeSelector", () => {
  const body = ':where(body[data-cdr-module="import"])';

  it("conditions ordinary selectors on the module on screen, without adding specificity", () => {
    expect(scopeSelector(".btn", "import")).toBe(`${body} .btn`);
    expect(scopeSelector("table td.num", "import")).toBe(`${body} table td.num`);
    expect(scopeSelector("*", "import")).toBe(`${body} *`);
    expect(scopeSelector("*::before", "import")).toBe(`${body} *::before`);
    expect(scopeSelector("a:hover > .icon", "import")).toBe(`${body} a:hover > .icon`);
    expect(scopeSelector("#root", "import")).toBe(`${body} #root`);
    expect(scopeSelector("button", "import")).toBe(`${body} button`);
  });

  it("keeps :root, html and body as themselves, with the condition attached", () => {
    expect(scopeSelector(":root", "search")).toBe(':root:where([data-cdr-module="search"])');
    expect(scopeSelector("html", "search")).toBe('html:where([data-cdr-module="search"])');
    expect(scopeSelector("body", "search")).toBe('body:where([data-cdr-module="search"])');
  });

  it("keeps what follows a root-like selector", () => {
    expect(scopeSelector("body .page", "import")).toBe('body:where([data-cdr-module="import"]) .page');
    expect(scopeSelector("body:has(#cdr-ws-ctx) .breadcrumbs", "import")).toBe(
      'body:where([data-cdr-module="import"]):has(#cdr-ws-ctx) .breadcrumbs',
    );
    expect(scopeSelector("html[data-theme='dark'] .x", "location")).toBe('html:where([data-cdr-module="location"])[data-theme=\'dark\'] .x');
    expect(scopeSelector(":root.compact > .x", "location")).toBe(':root:where([data-cdr-module="location"]).compact > .x');
  });

  it("does not take a longer name for a root-like selector", () => {
    expect(scopeSelector("body-text", "import")).toBe(`${body} body-text`);
    expect(scopeSelector("html-view", "import")).toBe(`${body} html-view`);
    expect(scopeSelector("rooted", "import")).toBe(`${body} rooted`);
  });
});

type FakeRule = { type: string; selectors?: string[]; parent?: { type: string; name?: string } };

function run(file: string, rules: FakeRule[]) {
  const root = { source: { input: { file } }, walkRules: (cb: (r: FakeRule) => void) => rules.forEach(cb) };
  cssScope().Once(root as never);
  return rules;
}

describe("cssScope plugin", () => {
  it("conditions a module's stylesheet on that module (Windows paths too)", () => {
    const [a, b] = run(String.raw`C:\app\src\styles\cdr-search\styles.css`, [
      { type: "rule", selectors: [":root", "body"] },
      { type: "rule", selectors: [".card", ".panel h2"] },
    ]);
    expect(a.selectors).toEqual([':root:where([data-cdr-module="search"])', 'body:where([data-cdr-module="search"])']);
    expect(b.selectors).toEqual([':where(body[data-cdr-module="search"]) .card', ':where(body[data-cdr-module="search"]) .panel h2']);
  });

  it("leaves keyframe steps alone", () => {
    const [step] = run("/app/src/styles/cdr-import/global.css", [
      { type: "rule", selectors: ["from", "50%", "to"], parent: { type: "atrule", name: "keyframes" } },
    ]);
    expect(step.selectors).toEqual(["from", "50%", "to"]);
  });

  it("leaves other stylesheets alone (third-party and the shell)", () => {
    for (const file of ["/app/node_modules/maplibre-gl/dist/maplibre-gl.css", "/app/public/cdr-workspace-shell.css", "/app/src/other.css", "/app/src/styles.css", "/app/src/kh/pages/x.css", ""]) {
      const [rule] = run(file, [{ type: "rule", selectors: [".maplibregl-map"] }]);
      expect(rule.selectors).toEqual([".maplibregl-map"]);
    }
  });
});
