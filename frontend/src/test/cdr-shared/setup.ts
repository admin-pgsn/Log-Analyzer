import "@testing-library/jest-dom/vitest";

import { configure } from "@testing-library/react";

// from the import module's tests: a screen's lazy imports are slow when the machine is busy
configure({ asyncUtilTimeout: 8000 });

// from the search module's tests: jsdom has no ResizeObserver (the charts and the graph use it)
class RO {
  observe() {}
  unobserve() {}
  disconnect() {}
}
globalThis.ResizeObserver = globalThis.ResizeObserver || (RO as unknown as typeof ResizeObserver);
