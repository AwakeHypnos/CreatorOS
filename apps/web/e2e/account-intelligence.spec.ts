import { expect, test } from "@playwright/test";

test("账号名称在未配置数据 API 时显示具体配置动作", async ({ page }) => {
  /** 收集浏览器错误，确保成功渲染不掩盖运行时异常。 */
  const consoleErrors: string[] = [];
  page.on("console", (message) => {
    if (message.type() === "error") consoleErrors.push(message.text());
  });

  await page.goto("/");
  const panel = page.locator("#account-intelligence");
  await expect(panel.getByRole("heading", { name: "输入名称或主页链接，读取可证明的数据" })).toBeVisible();

  await panel.getByPlaceholder("输入账号名称，或粘贴 https:// 主页链接").fill("示例账号");
  await panel.getByRole("button", { name: "立即查询" }).click();

  await expect(panel.getByText("需要配置", { exact: true })).toBeVisible();
  await expect(panel.getByText(/名称查询需要配置许可\/官方数据 API 或 Brave Search API/)).toBeVisible();
  await expect(panel.getByText("尚未解析账号")).toBeVisible();
  await expect(page.locator("[data-nextjs-dialog]")).toHaveCount(0);
  expect(consoleErrors).toEqual([]);

  await page.screenshot({ path: "/tmp/creatoros-account-intelligence-runtime.png", fullPage: true });
});
