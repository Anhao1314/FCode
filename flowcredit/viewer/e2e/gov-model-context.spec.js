import { test, expect } from "@playwright/test";

test("治理 Composer 的徽章、菜单和请求使用同一个 Chat 模型状态", async ({ page }) => {
  const workModels = [
    { key: "worker", label: "Work 专用", model: "work-worker", available: true },
    { key: "mock", label: "离线", model: "mock", available: true },
  ];
  const chatModels = [
    { key: "mock", model: "mock", available: true, supportsEffort: false },
    { key: "reasoner", label: "治理对话", model: "test-reasoner", available: true, supportsEffort: true },
  ];
  await page.addInitScript(() => {
    localStorage.setItem("fa.model", JSON.stringify({ key: "worker", effort: "medium", touched: true }));
    localStorage.setItem("fa.chatModel", JSON.stringify({ key: "reasoner", effort: "medium", touched: true }));
  });
  await page.route("**/api/models", route => route.fulfill({ json: { models: workModels, default: "worker" } }));
  await page.route("**/api/chat/models", route => route.fulfill({ json: { models: chatModels, default: "mock" } }));
  await page.route("**/api/gov/chat/threads", route => route.fulfill({ json: { threads: [] } }));
  await page.route("**/api/gov/chat/threads/*", route => route.fulfill({ json: { messages: [] } }));
  await page.route("**/api/gov/chat/send", async route => {
    const frames = [
      ["start", { thread_id: "gov-model-thread", thread_title: "模型上下文", assistant_id: "gov-answer" }],
      ["done", { message: { id: "gov-answer", text: "完成", usage: {} } }],
    ];
    await route.fulfill({
      headers: { "Content-Type": "text/event-stream" },
      body: frames.map(([type, data]) => `data: ${JSON.stringify({ type, ...data })}\n\n`).join(""),
    });
  });
  await page.goto("/");
  await page.waitForSelector('body[data-booted="1"]');
  await expect(page.locator("#model-label")).toHaveText("work-worker");
  await page.locator('#zone-switch [data-zone="gov"]').click();
  const badge = page.locator("#model-btn");
  const chatMenu = page.locator("#chat-model-menu");
  const workMenu = page.locator("#work-model-menu");
  await expect(page.locator("#model-label")).toHaveText("test-reasoner · 标准");
  await expect(badge).toHaveAttribute("aria-controls", "chat-model-menu");
  await badge.click();
  await expect(chatMenu).toBeVisible();
  await expect(workMenu).toBeHidden();
  await expect(chatMenu.locator('[data-chatmodel-pick="reasoner"]')).toHaveAttribute("aria-pressed", "true");
  await chatMenu.locator('[data-chatmodel-pick="mock"]').click();
  await expect(page.locator("#model-label")).toHaveText("offline-mock");
  // Even a choice shared by both catalogs must not reset the Work choice.
  expect(await page.evaluate(() => JSON.parse(localStorage.getItem("fa.model")).key)).toBe("worker");
  await badge.click();
  await chatMenu.locator('[data-chatmodel-pick="reasoner"]').click();
  await expect(page.locator("#model-label")).toHaveText("test-reasoner · 标准");

  const input = page.locator("#composer-ta");
  await input.fill("核对治理模型上下文");
  const request = page.waitForRequest(req => req.method() === "POST" && new URL(req.url()).pathname === "/api/gov/chat/send");
  await input.press("Enter");
  expect((await request).postDataJSON()).toMatchObject({ model: "reasoner" });
  await expect(page.locator("#gov-dialog-stream .chat-msg.assistant")).toContainText("完成");
  await page.locator('#zone-switch [data-zone="work"]').click();
  await expect(page.locator("#model-label")).toHaveText("work-worker");
});
