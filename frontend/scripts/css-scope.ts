// PostCSS plugin: every stylesheet under src/styles/cdr-<name>/ applies only while that module is the one on screen.
//
// The three modules were three applications, each with a global stylesheet (`body`, `:root`, `*`, `button`, `.btn`, ...). Those rules
// styled the whole page, including the shared shell's header and tabs, which sit outside the app's own root. In one bundle the three
// would collide. So the application marks the page with the module on screen (`<html data-cdr-module="import">` and the same on
// `<body>`, src/app/cdr-shell/CdrApp.tsx) and every rule of that module's stylesheet is conditioned on it:
//
//   :root / html / body   ->  the same element, with the condition attached:  body:where([data-cdr-module="import"])
//   anything else         ->  the rule as it was, below a body that carries the condition:  :where(body[data-cdr-module="import"]) .btn
//
// `:where()` adds no specificity, so the cascade inside the module AND against the shell's own stylesheet is exactly what it was. A rule
// means what it meant, but only while its module is the one shown. Keyframe steps and at-rules without selectors are left alone;
// third-party stylesheets (maplibre, xyflow) and the shell's are not under src/styles/cdr-* and are not touched.

const MODULE_CSS = /\/src\/styles\/cdr-([a-z]+)\/.*\.css$/;
const ROOT_LIKE = /^(:root|html|body)(?![\w-])(.*)$/s;

export function scopeSelector(selector: string, module: string): string {
  const sel = selector.trim();
  const condition = `[data-cdr-module="${module}"]`;
  const root = sel.match(ROOT_LIKE);
  if (root) return `${root[1]}:where(${condition})${root[2]}`;
  return `:where(body${condition}) ${sel}`;
}

// The parts of PostCSS this plugin touches (kept minimal so the build does not depend on PostCSS's own typings).
interface CssNode {
  type: string;
  name?: string;
  parent?: CssNode;
  selectors?: string[];
}
interface CssRoot {
  source?: { input: { file?: string } };
  walkRules(callback: (rule: CssNode) => void): void;
}

function insideKeyframes(rule: CssNode): boolean {
  for (let parent = rule.parent; parent; parent = parent.parent) {
    if (parent.type === "atrule" && /keyframes$/i.test(parent.name ?? "")) return true;
  }
  return false;
}

export function cssScope() {
  return {
    postcssPlugin: "cdr-css-scope",
    Once(root: CssRoot) {
      const file = (root.source?.input.file ?? "").replaceAll("\\", "/");
      const match = file.match(MODULE_CSS);
      if (!match) return;
      const module = match[1];
      root.walkRules((rule) => {
        if (insideKeyframes(rule) || !rule.selectors) return;
        rule.selectors = rule.selectors.map((s) => scopeSelector(s, module));
      });
    },
  };
}
cssScope.postcss = true;
