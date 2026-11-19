import { describe, expect, it } from "vitest";
import { devAuthorization, TOKEN_ENV } from "./dev-auth.mjs";

const TOKEN = "SAMPLE-D3-v1-DEV.eyJzdWIiOiJTQU1QTEUifQ.abcdefghijklmnopqrstuvwxyz012345";
const reader = (content) => () => content;

describe("DEV-only proxy credential (P1-B2)", () => {
  it("adds the header only for the dev server with a configured DEV token", () => {
    const env = { [TOKEN_ENV]: "D:/claude-tmp/d3-dev-token.txt" };
    expect(devAuthorization({ command: "serve", mode: "development", env, readFile: reader(`${TOKEN}\n`) }))
      .toBe(`Bearer ${TOKEN}`);
  });

  it("is never active for builds or production", () => {
    const env = { [TOKEN_ENV]: "x" };
    const read = () => {
      throw new Error("must not read the token file");
    };
    expect(devAuthorization({ command: "build", mode: "development", env, readFile: read })).toBeNull();
    expect(devAuthorization({ command: "serve", mode: "production", env, readFile: read })).toBeNull();
    expect(
      devAuthorization({ command: "serve", mode: "development", env: { ...env, NODE_ENV: "production" }, readFile: read }),
    ).toBeNull();
  });

  it("is inactive without a token file and refuses anything but a DEV SAMPLE token", () => {
    expect(devAuthorization({ command: "serve", mode: "development", env: {}, readFile: reader(TOKEN) })).toBeNull();
    for (const bad of ["Bearer abc", "eyJhbGciOiJIUzI1NiJ9.e30.sig", "", "SAMPLE-D3-v1-DEV.short.x"]) {
      expect(() =>
        devAuthorization({ command: "serve", mode: "development", env: { [TOKEN_ENV]: "f" }, readFile: reader(bad) }),
      ).toThrow(/does not contain a DEV SAMPLE token/);
    }
  });

  it("never puts the token into the error message", () => {
    const leaked = `${TOKEN}-tampered!`;
    try {
      devAuthorization({ command: "serve", mode: "development", env: { [TOKEN_ENV]: "f" }, readFile: reader(leaked) });
    } catch (error) {
      expect(String(error)).not.toContain("SAMPLE-D3-v1-DEV.");
    }
  });
});
