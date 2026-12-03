import { defineConfig } from "@playwright/test";
import { resolve } from "node:path";

export default defineConfig({
  globalSetup: "./e2e/setup.ts",
  testDir: "./e2e",
  outputDir: "../.runtime/playwright-results",
  timeout: 65_000,
  workers: 1,
  reporter: "list",
  use: {
    baseURL: process.env.TEST_WEB_URL || "http://127.0.0.1:3000",
    channel: "chromium",
    launchOptions: {
      executablePath: process.env.TEST_BROWSER_PATH ? resolve(process.env.TEST_BROWSER_PATH) : undefined,
    },
    viewport: { width: 1440, height: 900 },
  },
});
