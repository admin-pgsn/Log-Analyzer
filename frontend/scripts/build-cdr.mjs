// The production build of the CDR screens for the host application: builds into frontend/cdr-dist (the folder the backend serves and the
// Docker image copies), runs the bundle guard on it, then removes the build manifest (it is only needed for the guard and must not be served).
//   npm run build:cdr
import { spawnSync } from "node:child_process";
import { rmSync } from "node:fs";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";

const here = dirname(fileURLToPath(import.meta.url));
const root = resolve(here, ".."); // frontend/
const outDir = "cdr-dist"; // relative to frontend/
const run = (args, env = {}) => {
  const r = spawnSync(process.execPath, args, { cwd: root, stdio: "inherit", env: { ...process.env, ...env } });
  if (r.status !== 0) process.exit(r.status ?? 1);
};

run([resolve(root, "node_modules/typescript/bin/tsc"), "-p", "tsconfig.cdr.json"]);
run([resolve(root, "node_modules/vite/bin/vite.js"), "build", "--config", "vite.cdr.config.ts"], { CDR_OUT_DIR: outDir });
run([resolve(here, "check-bundle.mjs")], { CDR_OUT_DIR: outDir });
rmSync(resolve(root, outDir, ".vite"), { recursive: true, force: true });
console.log("built frontend/cdr-dist (guard passed, manifest removed)");
