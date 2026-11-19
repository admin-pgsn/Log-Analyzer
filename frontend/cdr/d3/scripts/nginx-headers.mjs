// Reads the EXACT security headers from the existing Nginx snippet (read-only).
//
// infra/nginx/snippets/security-headers.conf is the single source of truth. Every
// non-comment line must be `add_header <Name> "<value>" always;`. Anything else - a missing
// CSP, an unquoted or multi-line value, a duplicate header, an unknown directive - is an
// error: the parser never guesses.
import { readFileSync } from "node:fs";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";

const HERE = dirname(fileURLToPath(import.meta.url));
export const NGINX_SECURITY_HEADERS = resolve(
  HERE,
  "..",
  "..",
  "infra",
  "nginx",
  "snippets",
  "security-headers.conf",
);

const LINE = /^add_header\s+([A-Za-z0-9-]+)\s+"([^"\r\n]*)"\s+always;$/;

export class NginxHeaderError extends Error {}

export function parseNginxHeaders(text) {
  const headers = new Map();
  text.split(/\r?\n/).forEach((raw, index) => {
    const line = raw.trim();
    if (line === "" || line.startsWith("#")) return;
    const match = LINE.exec(line);
    if (!match) {
      throw new NginxHeaderError(`line ${index + 1}: unrecognised directive`);
    }
    const [, name, value] = match;
    const key = name.toLowerCase();
    if (headers.has(key)) {
      throw new NginxHeaderError(`line ${index + 1}: duplicate header ${name}`);
    }
    headers.set(key, { name, value });
  });
  if (!headers.has("content-security-policy")) {
    throw new NginxHeaderError("Content-Security-Policy header not found");
  }
  return headers;
}

export function loadNginxHeaders(path = NGINX_SECURITY_HEADERS) {
  return parseNginxHeaders(readFileSync(path, "utf8"));
}
