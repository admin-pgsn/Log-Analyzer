// Static checks of the production build (frontend/dist). Exit code 1 on any failure.
//
// Fails on: development-only code or mock-session strings, credential-header names, VITE_
// variables, inline <script>/<style> or style= in HTML, data: URIs for fonts or any url(data:
// in CSS, http(s) URLs in index.html or CSS. Absolute URLs inside JS bundles are LISTED for
// review only (library bundles contain licence/documentation links that are never requested);
// the browser CSP check is the authoritative network test.
import { readdirSync, readFileSync, statSync } from "node:fs";
import { dirname, join, relative, resolve } from "node:path";
import { fileURLToPath } from "node:url";

const DIST = resolve(dirname(fileURLToPath(import.meta.url)), "..", "dist");

const FORBIDDEN_EVERYWHERE = [
  ["dev-only module path", /dev-only/],
  ["mock session module", /mockSession|createMockSession/],
  ["mock session label", /DEVELOPMENT MOCK/],
  ["development session label", /authenticated by the local development proxy/],
  ["SAMPLE development token prefix", /SAMPLE-D3-v1-DEV\./],
  ["credential header name", /\bAuthorization\b/],
  ["bearer scheme", /\bBearer\s/],
  ["VITE_ variable", /\bVITE_[A-Z0-9_]+/],
];

function files(dir) {
  return readdirSync(dir).flatMap((name) => {
    const path = join(dir, name);
    return statSync(path).isDirectory() ? files(path) : [path];
  });
}

export function checkBundle(dist = DIST) {
  const problems = [];
  const review = new Map();
  for (const path of files(dist)) {
    const rel = relative(dist, path).replaceAll("\\", "/");
    const text = readFileSync(path, "utf8");
    for (const [label, pattern] of FORBIDDEN_EVERYWHERE) {
      if (pattern.test(text)) problems.push(`${rel}: ${label}`);
    }
    if (rel.endsWith(".html")) {
      if (/<script(?![^>]*\bsrc=)[^>]*>/i.test(text)) problems.push(`${rel}: inline <script>`);
      if (/<style[\s>]/i.test(text)) problems.push(`${rel}: inline <style>`);
      if (/\sstyle\s*=/i.test(text)) problems.push(`${rel}: style= attribute`);
      if (/https?:\/\//i.test(text)) problems.push(`${rel}: absolute URL in HTML`);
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
