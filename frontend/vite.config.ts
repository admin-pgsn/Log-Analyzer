import react from '@vitejs/plugin-react'
import { configDefaults, defineConfig } from 'vitest/config'

export default defineConfig({
  plugins: [react()],
  server: {
    port: 5173,
    // On this computer "localhost" resolved only to the IPv6 address, so http://127.0.0.1:5173 failed.
    // 127.0.0.1 works for both addresses (browsers fall back from IPv6) and stays private to this computer.
    host: '127.0.0.1',
    // The browser talks only to this dev server; /api calls are passed on to the backend.
    // Same origin, so no CORS configuration is needed. API_PROXY points it at another backend
    // (the browser walk-through runs one on its own throwaway database).
    proxy: { '/api': process.env.API_PROXY ?? 'http://127.0.0.1:8000' },
  },
  build: {
    // Fonts are always written as files, never inlined into the CSS as data: addresses: the page's security policy allows fonts from this
    // site only (font-src 'self', deploy/Caddyfile), and the browser logged a refusal for every inlined one.
    assetsInlineLimit: (file) => (/\.(woff2?|ttf|otf|eot)$/i.test(file) ? false : undefined),
  },
  test: {
    environment: 'jsdom',
    setupFiles: ['./src/test/setup.ts'],
    // The CDR screens (every folder named cdr-* under src) and scripts/ (their build tooling) are the "cdr" test project of vitest.config.ts,
    // with their own setup.
    exclude: [...configDefaults.exclude, 'src/**/cdr-*/**', 'scripts/**'],
    // Screens with many Mantine parts take more than the default 5 s to draw when several test files run at once.
    testTimeout: 20_000,
  },
})
