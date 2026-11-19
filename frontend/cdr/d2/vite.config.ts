import { defineConfig } from 'vitest/config'
import react from '@vitejs/plugin-react'

// The dev server proxies /api and /health to the FastAPI backend so the
// browser talks to one origin. Override the target with VITE_PROXY_TARGET.
const target = process.env.VITE_PROXY_TARGET || 'http://127.0.0.1:8000'

// Frontend integration (FE-INT): opt-in shared login + common navigation (integration/frontend/cdr-it-session.mjs).
const itSession = process.env.CDR_IT_SESSION === '1' && process.env.CDR_IT_PLUGIN
  ? [(await import(process.env.CDR_IT_PLUGIN)).cdrItSession({ app: 'd2' })] : []

export default defineConfig({
  plugins: [react(), ...itSession],
  server: {
    port: 5173,
    proxy: { '/api': target, '/health': target },
  },
  build: { chunkSizeWarningLimit: 1500 },
  test: {
    environment: 'jsdom',
    globals: true,
    setupFiles: './src/test/setup.ts',
    css: false,
  },
})
