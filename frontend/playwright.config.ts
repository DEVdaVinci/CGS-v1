import { fileURLToPath } from 'node:url'
import { defineConfig } from '@playwright/test'

export default defineConfig({
  testDir: './e2e',
  globalSetup: process.env.CGS_E2E_RELAY_SCRIPT
    ? fileURLToPath(new URL('./e2e-relay.cjs', import.meta.url))
    : undefined,
  outputDir: './test-results/browser-current',
  workers: 1,
  use: {
    extraHTTPHeaders: { 'X-CGS-Wiki-Read-Version': '10' },
    baseURL: process.env.CGS_E2E_URL ?? 'http://127.0.0.1:8000',
    channel: 'chrome',
    launchOptions: process.env.CGS_E2E_SOFTWARE_RENDERING === '1' ? { args: ['--disable-gpu'] } : undefined,
    viewport: { width: 1240, height: 840 },
  },
})
