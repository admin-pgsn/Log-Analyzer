// DEV SERVER proxy target (local demonstration). The host is always 127.0.0.1; only the port
// can be chosen with D3_API_PORT (default 8000), e.g. to run the DEV demo API
// (`python -m dev_only.demo api --port 8001`) next to another local API. Never used by the build.

export const API_PORT_ENV = "D3_API_PORT";

export function apiProxyTarget(env) {
  const raw = env[API_PORT_ENV];
  if (raw === undefined || raw === "") return "http://127.0.0.1:8000";
  const port = Number(raw);
  if (!/^\d{4,5}$/.test(String(raw)) || port <= 1024 || port > 65535) {
    throw new Error(`${API_PORT_ENV} must be a port number between 1025 and 65535`);
  }
  return `http://127.0.0.1:${port}`;
}
