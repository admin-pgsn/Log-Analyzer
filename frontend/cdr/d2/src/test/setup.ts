import '@testing-library/jest-dom/vitest'

// jsdom lacks ResizeObserver (used by Recharts / React Flow).
class RO { observe() {} unobserve() {} disconnect() {} }
globalThis.ResizeObserver = globalThis.ResizeObserver || (RO as unknown as typeof ResizeObserver)
