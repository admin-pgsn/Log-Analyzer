// DEVELOPMENT-ONLY credential path for local demonstrations (owner decision P1-B2, 2026-11-08).
//
// Used ONLY by the Vite DEV SERVER proxy (vite.config.js, command "serve"). The browser code
// never sees, stores or sends a credential: the proxy adds the Authorization header server-side
// to proxied /api requests. The token is a short-lived DEV SAMPLE token issued by
// `python -m dev_only.cli_token` and read from a LOCAL FILE outside the repository whose path is
// given in the environment variable D3_DEV_TOKEN_FILE. Refused for `vite build`, production
// mode or NODE_ENV=production; never part of the bundle (this file is not under src/).
// The backend still authenticates the token and checks case access (Step 7); SAMPLE
// principals are refused in production. M-02 (platform session contract) remains missing.

export const TOKEN_ENV = "D3_DEV_TOKEN_FILE";
// Format of the DEV-ONLY SAMPLE identity provider: SAMPLE-D3-v1-DEV.<claims>.<hmac>
export const DEV_TOKEN_PATTERN = /^SAMPLE-D3-v1-DEV\.[A-Za-z0-9_-]{8,4096}\.[A-Za-z0-9_-]{16,256}$/;

/**
 * The Authorization header value for proxied requests, or null when the dev credential path
 * is not active. Throws when a token file is configured but does not hold a DEV SAMPLE token.
 */
export function devAuthorization({ command, mode, env, readFile }) {
  if (command !== "serve" || mode === "production" || env.NODE_ENV === "production") {
    return null;
  }
  const file = env[TOKEN_ENV];
  if (!file) {
    return null;
  }
  const token = String(readFile(file)).trim();
  if (!DEV_TOKEN_PATTERN.test(token)) {
    throw new Error(`${TOKEN_ENV} does not contain a DEV SAMPLE token`);
  }
  return `Bearer ${token}`;
}
