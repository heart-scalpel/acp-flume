import { defineConfig } from "@playwright/test"

const baseURL = "http://127.0.0.1:21728"
export default defineConfig({
  testDir: "tests",
  workers: 1,
  retries: 0,
  reporter: "line",
  use: { baseURL, channel: "chrome", viewport: { width: 1440, height: 900 }, screenshot: "only-on-failure" },
  webServer: {
    command: "uv run --locked --directory .. python -m tests.desk_server",
    url: `${baseURL}/api/ready`,
    timeout: 45000,
    reuseExistingServer: false,
    gracefulShutdown: { signal: "SIGTERM", timeout: 7500 },
  },
})
