import { defineConfig } from "@playwright/test";

/** 为本地端到端测试同时启动真实 API 与 Next.js 工作台。 */
export default defineConfig({
  testDir: "./e2e",
  timeout: 30_000,
  use: {
    baseURL: "http://localhost:3000",
    trace: "retain-on-failure",
  },
  webServer: [
    {
      command:
        "../../backend/.venv/bin/uvicorn creatoros.bootstrap.api:app --app-dir ../../backend/src --host 127.0.0.1 --port 8000",
      port: 8000,
      reuseExistingServer: true,
      timeout: 30_000,
    },
    {
      command: "pnpm dev",
      port: 3000,
      reuseExistingServer: true,
      timeout: 30_000,
    },
  ],
});
