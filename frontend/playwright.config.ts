import { defineConfig } from '@playwright/test';

// Las pruebas usan los builds de producción: antes hay que correr `npm run build`.
export default defineConfig({
  testDir: 'e2e',
  fullyParallel: true,
  forbidOnly: !!process.env['CI'],
  retries: 0,
  // Holgado a propósito: una máquina lenta no debe hacer fallar una prueba.
  expect: { timeout: 15_000 },
  reporter: 'list',
  use: {
    baseURL: 'http://localhost:4200',
    browserName: 'chromium',
    // En local se puede usar un navegador ya instalado: PLAYWRIGHT_CHANNEL=msedge o chrome.
    channel: process.env['PLAYWRIGHT_CHANNEL'],
  },
  webServer: {
    command: 'node scripts/preview.mjs',
    url: 'http://localhost:4210',
    reuseExistingServer: false,
  },
});
