import react from '@vitejs/plugin-react'
import { defineConfig } from 'vitest/config'

// One project, two sets of tests with different set-up: the main app (vite.config.ts, Mantine) and the CDR Analysis screens (the cdr-* folders of src,
// built separately by vite.cdr.config.ts). `npm test` runs both.
export default defineConfig({
  test: {
    projects: [
      { extends: './vite.config.ts', test: { name: 'main' } },
      {
        plugins: [react()],
        test: {
          name: 'cdr',
          include: ['src/**/cdr-*/**/*.test.{ts,tsx}', 'scripts/**/*.test.ts'],
          environment: 'jsdom',
          globals: true,
          css: false,
          testTimeout: 20_000, // the lazy imports of the screen tests are slow when the machine is busy
          setupFiles: ['./src/test/cdr-shared/setup.ts'],
          env: { VITE_DEMO_MODE: 'true' }, // the import screens' tests use synthetic demo data explicitly
        },
      },
    ],
  },
})
