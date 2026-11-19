import { cleanup, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

const maplibre = vi.hoisted(() => {
  const instances: Array<{ options: unknown; handlers: Record<string, () => void>; removed: boolean }> =
    [];
  let failWith: Error | null = null;
  class FakeMap {
    handlers: Record<string, () => void> = {};
    removed = false;
    constructor(public options: unknown) {
      if (failWith) throw failWith;
      instances.push(this);
    }
    on(event: string, handler: () => void) {
      this.handlers[event] = handler;
      return this;
    }
    remove() {
      this.removed = true;
    }
  }
  return {
    instances,
    setFailure: (error: Error | null) => {
      failWith = error;
    },
    FakeMap,
    // Plain array (not vi.fn): restoreMocks would clear call history recorded at import time.
    workerUrls: [] as unknown[],
  };
});

vi.mock("maplibre-gl", () => ({
  Map: maplibre.FakeMap,
  setWorkerUrl: (url: unknown) => maplibre.workerUrls.push(url),
}));

import { EMPTY_STYLE } from "./emptyStyle";
import { MapShell } from "./MapShell";

afterEach(() => {
  cleanup();
  maplibre.instances.length = 0;
  maplibre.setFailure(null);
});

describe("EMPTY_STYLE", () => {
  it("has no sources, glyphs, sprite or URLs", () => {
    expect(EMPTY_STYLE.sources).toEqual({});
    expect(EMPTY_STYLE.glyphs).toBeUndefined();
    expect(EMPTY_STYLE.sprite).toBeUndefined();
    expect(JSON.stringify(EMPTY_STYLE)).not.toMatch(/https?:|\/\/|mapbox|maptiler|openstreetmap/i);
    expect(EMPTY_STYLE.layers.map((l) => l.type)).toEqual(["background"]);
  });
});

describe("MapShell", () => {
  it("registers a same-origin worker URL", () => {
    expect(maplibre.workerUrls).toHaveLength(1);
    const url = String(maplibre.workerUrls[0]);
    expect(url).not.toMatch(/^(https?:)?\/\//);
    expect(url).toContain("maplibre-gl-worker");
  });

  it("starts MapLibre with the local empty style only and reports ready", async () => {
    const { container, unmount } = render(<MapShell />);
    expect(maplibre.instances).toHaveLength(1);
    const options = maplibre.instances[0].options as Record<string, unknown>;
    expect(options.style).toBe(EMPTY_STYLE);
    expect(options.attributionControl).toBe(false);
    expect(container.querySelector("[data-notice='approximate-location']")).not.toBeNull();
    maplibre.instances[0].handlers.load();
    await waitFor(() =>
      expect(container.querySelector("[data-map-status]")?.getAttribute("data-map-status")).toBe(
        "ready",
      ),
    );
    unmount();
    expect(maplibre.instances[0].removed).toBe(true);
  });

  it("shows a WebGL-unavailable fallback instead of failing", () => {
    maplibre.setFailure(new Error("Failed to initialize WebGL"));
    const { container } = render(<MapShell />);
    expect(container.querySelector("[data-map-status]")?.getAttribute("data-map-status")).toBe(
      "webgl-unavailable",
    );
    expect(screen.getByText(/does not provide WebGL/)).toBeTruthy();
  });

  it("reports other start-up errors as errors", () => {
    maplibre.setFailure(new Error("something else"));
    const { container } = render(<MapShell />);
    expect(container.querySelector("[data-map-status]")?.getAttribute("data-map-status")).toBe(
      "error",
    );
  });
});
