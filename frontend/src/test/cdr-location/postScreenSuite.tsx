/** Shared Vitest suite for the case screens that query with a POST body on submit. Test-only. */
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import type { ReactElement } from "react";
import { afterEach, describe, expect, it, vi } from "vitest";

import type { FetchLike } from "../../api/cdr-location/client";
import { errorBody, expectIdentifiersOnlyInBody, fillIdentifiers, fillPeriod, mockApi } from "./mockApi";

export type PostScreenConfig = {
  name: string;
  render: (fetchImpl: FetchLike) => ReactElement;
  path: RegExp;
  identifiers: string[];
  fill?: () => void;
  submit: string;
  success: unknown;
  assertSuccess: (container: HTMLElement) => Promise<void> | void;
  empty: unknown;
  emptyText: RegExp;
  notices: string[];
};

export function describePostScreen(config: PostScreenConfig) {
  describe(`${config.name} (standard API states)`, () => {
    afterEach(() => {
      cleanup();
      window.localStorage.clear();
      window.sessionStorage.clear();
    });

    const submit = () => {
      fillPeriod();
      fillIdentifiers(config.identifiers);
      config.fill?.();
      fireEvent.click(screen.getByRole("button", { name: config.submit }));
    };

    it("renders the form and the required notices without calling the API", () => {
      const api = mockApi([]);
      const { container } = render(config.render(api.fetchImpl));
      expect(screen.getByRole("button", { name: config.submit })).toBeTruthy();
      for (const notice of config.notices) {
        expect(container.querySelector(`[data-notice='${notice}']`)).not.toBeNull();
      }
      expect(api.calls).toHaveLength(0);
    });

    it("shows a loading state while the request is pending", async () => {
      const api = mockApi([{ match: config.path, method: "POST", pending: true }]);
      render(config.render(api.fetchImpl));
      submit();
      expect(await screen.findByText("Loading…")).toBeTruthy();
    });

    it("renders a successful response", async () => {
      const api = mockApi([{ match: config.path, method: "POST", body: config.success }]);
      const { container } = render(config.render(api.fetchImpl));
      submit();
      await screen.findByText(/Generated at/);
      await config.assertSuccess(container);
      expect(api.calls).toHaveLength(1);
      expect(api.calls[0].method).toBe("POST");
      expect(api.calls[0].url).toMatch(config.path);
    });

    it("shows the empty state", async () => {
      const api = mockApi([{ match: config.path, method: "POST", body: config.empty }]);
      render(config.render(api.fetchImpl));
      submit();
      expect(await screen.findByText(config.emptyText)).toBeTruthy();
    });

    it("401: session unavailable (platform session contract pending), no data rendered", async () => {
      const api = mockApi([{ match: config.path, method: "POST", status: 401, body: errorBody("UNAUTHENTICATED") }]);
      const { container } = render(config.render(api.fetchImpl));
      submit();
      const alert = await screen.findByText(/Session unavailable – platform session contract pending/);
      expect(alert).toBeTruthy();
      expect(container.querySelector("[data-failure='unauthenticated']")).not.toBeNull();
      expect(container.textContent).not.toContain("Fixed server message.");
    });

    it("403: not permitted", async () => {
      const api = mockApi([{ match: config.path, method: "POST", status: 403, body: errorBody("FORBIDDEN") }]);
      render(config.render(api.fetchImpl));
      submit();
      expect(await screen.findByText("Not permitted.")).toBeTruthy();
    });

    it("503 and network errors use fixed messages", async () => {
      const api = mockApi([{ match: config.path, method: "POST", status: 503, body: errorBody("UPSTREAM_UNAVAILABLE") }]);
      render(config.render(api.fetchImpl));
      submit();
      expect(await screen.findByText("Service unavailable.")).toBeTruthy();
      cleanup();
      const offline: FetchLike = async () => {
        throw new TypeError("offline");
      };
      render(config.render(offline));
      submit();
      expect(await screen.findByText(/Network error/)).toBeTruthy();
    });

    it("400: shows only fixed issue codes, never submitted values", async () => {
      const api = mockApi([
        {
          match: config.path,
          method: "POST",
          status: 400,
          body: errorBody("VALIDATION_ERROR", [{ issue: "range_too_long" }, { field: "x", issue: `bad ${config.identifiers[0] ?? "v"}` }]),
        },
      ]);
      const { container } = render(config.render(api.fetchImpl));
      submit();
      expect(await screen.findByText("The request is invalid.")).toBeTruthy();
      expect(container.textContent).toContain("range_too_long");
      const alertText = container.querySelector("[data-failure]")?.textContent ?? "";
      for (const id of config.identifiers) expect(alertText).not.toContain(id);
    });

    it("sends identifiers only in the POST body (never URL, storage or console)", async () => {
      const log = vi.spyOn(console, "log");
      const api = mockApi([{ match: config.path, method: "POST", body: config.empty }]);
      render(config.render(api.fetchImpl));
      submit();
      await screen.findByText(config.emptyText);
      expectIdentifiersOnlyInBody(api.calls, config.identifiers);
      expect(api.calls[0].headers["content-type"]).toBe("application/json");
      expect(log).not.toHaveBeenCalled();
    });
  });
}
