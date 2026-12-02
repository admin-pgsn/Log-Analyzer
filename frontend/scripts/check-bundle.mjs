// Static checks of the production build of the CDR screens (dist-cdr/, or CDR_OUT_DIR). Exit code 1 on any failure.
//
// Fails on: development-only code or mock-session strings, VITE_ variables, inline <script>/<style> or style= in HTML, data: URIs for
// fonts or any url(data: in CSS, http(s) URLs in index.html or CSS (a data: URI is not a request and is ignored). Absolute URLs inside
// JS bundles are LISTED for review only (library bundles contain licence/documentation links that are never requested); the browser
// CSP check is the authoritative network test.
//
// The location module must not handle credentials at all: "Authorization" and "Bearer" are forbidden in ITS chunks (found through the
// build manifest: the module's entry and everything it imports). The import and search modules legitimately contain them (the import
// module's optional development token, the search module's HTTP library), so those two rules are not applied to their chunks.
import { readdirSync, readFileSync, statSync } from "node:fs";
import { dirname, join, relative, resolve } from "node:path";
import { fileURLToPath } from "node:url";

const HERE = dirname(fileURLToPath(import.meta.url));
const DIST = resolve(HERE, "..", process.env.CDR_OUT_DIR || "dist-cdr");
const LOCATION_ENTRY = "src/app/cdr-location/Module.tsx";

const FORBIDDEN_EVERYWHERE = [
  ["dev-only module path", /dev-only/],
  ["mock session module", /mockSession|createMockSession/],
  ["mock session label", /DEVELOPMENT MOCK/],
  ["development session label", /authenticated by the local development proxy/],
  ["SAMPLE development token prefix", /SAMPLE-D3-v1-DEV\./],
  ["VITE_ variable", /\bVITE_[A-Z0-9_]+/],
];
const FORBIDDEN_IN_LOCATION = [
  ["credential header name", /\bAuthorization\b/],
  ["bearer scheme", /\bBearer\s/],
];

/** The files of the location module: its entry chunk and everything that chunk imports (statically or dynamically). */
function locationFiles(dist) {
  let manifest;
  try {
    manifest = JSON.parse(readFileSync(join(dist, ".vite", "manifest.json"), "utf8"));
  } catch {
    return null;
  }
  if (!manifest[LOCATION_ENTRY]) return null;
  const seen = new Set();
  const out = new Set();
  const visit = (key) => {
    if (seen.has(key) || !manifest[key]) return;
    seen.add(key);
    const chunk = manifest[key];
    out.add(chunk.file);
    for (const css of chunk.css ?? []) out.add(css);
    // Lazy imports are followed only from the location module's own files (its map is loaded on demand): the main entry lists EVERY
    // module as a lazy import, and following those would pull the import and search modules into "the location module".
    const lazy = `/${key}`.includes("/cdr-location/") ? (chunk.dynamicImports ?? []) : [];
    for (const next of [...(chunk.imports ?? []), ...lazy]) visit(next);
  };
  visit(LOCATION_ENTRY);
  return out;
}

function files(dir) {
  return readdirSync(dir).flatMap((name) => {
    const path = join(dir, name);
    return statSync(path).isDirectory() ? files(path) : [path];
  });
}

export function checkBundle(dist = DIST) {
  const problems = [];
  const review = new Map();
  const location = locationFiles(dist);
  if (location === null) problems.push("no build manifest with the location module (dist-cdr/.vite/manifest.json): cannot scope the credential check");
  for (const path of files(dist)) {
    const rel = relative(dist, path).replaceAll("\\", "/");
    if (rel.startsWith(".vite/")) continue; // the manifest itself names modules by path
    const text = readFileSync(path, "utf8");
    for (const [label, pattern] of FORBIDDEN_EVERYWHERE) {
      if (pattern.test(text)) problems.push(`${rel}: ${label}`);
    }
    if (location?.has(rel)) {
      for (const [label, pattern] of FORBIDDEN_IN_LOCATION) {
        if (pattern.test(text)) problems.push(`${rel}: ${label} (location module)`);
      }
    }
    if (rel.endsWith(".html")) {
      if (/<script(?![^>]*\bsrc=)[^>]*>/i.test(text)) problems.push(`${rel}: inline <script>`);
      if (/<style[\s>]/i.test(text)) problems.push(`${rel}: inline <style>`);
      if (/\sstyle\s*=/i.test(text)) problems.push(`${rel}: style= attribute`);
      if (/https?:\/\//i.test(text.replace(/data:[^"]*/gi, ""))) problems.push(`${rel}: absolute URL in HTML`);
    }
    if (rel.endsWith(".css")) {
      // data: IMAGES are allowed by the existing CSP (img-src 'self' data: blob:) and are used
      // by maplibre-gl.css for its control icons; they are counted for review. Any other
      // data: type (fonts, scripts, styles) fails.
      for (const match of text.matchAll(/url\(\s*["']?data:([a-z0-9.+/-]*)/gi)) {
        if (match[1].toLowerCase().startsWith("image/")) {
          review.set(`css data:${match[1].toLowerCase()}`, (review.get(`css data:${match[1].toLowerCase()}`) ?? 0) + 1);
        } else {
          problems.push(`${rel}: non-image data: URI in CSS (${match[1] || "unknown"})`);
        }
      }
      if (/url\(\s*["']?https?:/i.test(text)) problems.push(`${rel}: external URL in CSS`);
      if (/@import/i.test(text)) problems.push(`${rel}: @import in CSS`);
    }
    if (/data:(font|application\/(x-)?font)/i.test(text)) problems.push(`${rel}: data: font`);
    if (/\.(m?js)$/.test(rel)) {
      for (const match of text.matchAll(/https?:\/\/[A-Za-z0-9.-]+/g)) {
        review.set(match[0], (review.get(match[0]) ?? 0) + 1);
      }
    }
  }
  return { problems, review: Object.fromEntries([...review].sort()) };
}

if (process.argv[1] && resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
  const { problems, review } = checkBundle();
  console.log(JSON.stringify({ problems, absolute_url_hosts_for_review: review }, null, 2));
  process.exit(problems.length ? 1 : 0);
}
