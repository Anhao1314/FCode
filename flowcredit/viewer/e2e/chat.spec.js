import { test, expect } from "@playwright/test";

/* 对话工具循环：脚本化 write_file（FCODE_CHAT_MOCK_TOOLS）在离线环境
   确定性产生一张带真实 diff 的写入审批卡——允许/拒绝两条路都要走通。 */

async function newChat(page) {
  await page.goto("/");
  // boot 的 newChat() 会把视图打回首页；早于 boot 的点击会被它覆盖。
  await page.waitForSelector('body[data-booted="1"]', { state: "attached" });
  // 新对话落在 chat 语境的空态舞台(mode 仍是 empty);发出首条消息后才进 chat 视图
  await page.getByRole("button", { name: "新对话" }).first().click();
  await expect(page.locator("#composer-ta")).toHaveAttribute("placeholder", "给 FCode 发消息…");
}

test("写入审批:卡片含 diff 与动词化标题,允许后运行继续", async ({ page }) => {
  await newChat(page);
  const ta = page.locator("#composer-ta");
  await ta.fill("帮我在工作区写一个 e2e-note.txt");
  await ta.press("Enter");

  // 审批卡:写入影响区带真实 diff(主机执行前算好),标题动词化
  const approval = page.locator(".chat-tool-approval");
  await expect(approval).toBeVisible({ timeout: 20_000 });
  await expect(approval).toContainText("关键审批 · 这个调用需要你确认");
  await expect(approval).toContainText("+written by e2e");
  await expect(approval).toContainText("新建文件");
  await expect(approval).toContainText("e2e-note.txt");

  // 允许 → 工具卡转完成 → 跟进文本回答
  await approval.locator("[data-tool-allow]").click();
  await expect(page.locator(".chat-tool").first()).toContainText("完成", { timeout: 20_000 });
  await expect(page.locator(".chat-msg").last()).toContainText("离线 Mock 回复", { timeout: 20_000 });

  // 聊天线程的上下文容量圆圈：读 thread budget，而不是运行 trace
  await expect(page.locator("#ctx-ring")).toBeVisible();
  await expect(page.locator("#ctx-ring")).toHaveAttribute("title", /上下文容量 \d+%/);
  await expect(page.locator("#ctx-ring .ctx-pct")).toHaveCount(0);
});

test("拒绝审批:不执行写入,流程给出显式结果", async ({ page }) => {
  await newChat(page);
  const ta = page.locator("#composer-ta");
  await ta.fill("再写一次");
  await ta.press("Enter");
  const approval = page.locator(".chat-tool-approval");
  await expect(approval).toBeVisible({ timeout: 20_000 });
  await approval.locator("[data-tool-deny]").click();
  // 工具卡进入失败态,线程里不再有等待中的审批
  await expect(page.locator(".chat-tool").first()).toContainText(/失败|已拒绝/, { timeout: 20_000 });
  await expect(page.locator(".chat-tool-approval")).toHaveCount(0);
});

test("对话模型菜单:当前模型可见,管理配置入口可达", async ({ page }) => {
  const runtimeErrors = [];
  page.on("pageerror", error => runtimeErrors.push(error.message));
  await newChat(page);

  await page.locator("#model-btn").click();
  const menu = page.locator("#chat-model-menu");
  await expect(menu).toBeVisible();
  await expect(menu.locator(".chat-model-card")).toBeVisible();
  await expect(menu.locator("[data-chatmodel-effort-toggle]")).toHaveCount(0);
  await expect(menu.locator('[data-chatmodel-pick="mock"]')).toHaveAttribute("aria-pressed", "true");
  await expect(menu.getByText("当前", { exact: true })).toBeVisible();

  await menu.locator("[data-chatmodel-settings]").click();
  await expect(page.locator("#settings-page")).toBeVisible();
  await expect(page.locator("#set-model")).toBeVisible();
  await expect(page.locator("#settings-page")).toContainText("全局模型目录");
  expect(runtimeErrors).toEqual([]);
});

test("历史对话:权限菜单可键盘切换,下一条消息携带新档位", async ({ page }) => {
  const runtimeErrors = [];
  const failedResponses = [];
  page.on("pageerror", error => runtimeErrors.push(error.message));
  page.on("response", response => {
    if (response.status() >= 400) failedResponses.push(`${response.status()} ${response.url()}`);
  });
  await newChat(page);
  const permission = page.locator("#approval-btn");
  await expect(permission).toBeVisible();
  await expect(permission).toContainText("关键审批");

  const ta = page.locator("#composer-ta");
  await ta.fill("建立一段需要重新打开的对话");
  await ta.press("Enter");
  const approval = page.locator(".chat-tool-approval");
  await expect(approval).toBeVisible({ timeout: 20_000 });
  await approval.locator("[data-tool-allow]").click();
  await expect(page.locator(".chat-msg").last()).toContainText("离线 Mock 回复", { timeout: 20_000 });

  const activeThread = page.locator("[data-chat-id].active").first();
  await expect(activeThread).toBeVisible();
  const threadId = await activeThread.getAttribute("data-chat-id");
  expect(threadId).toBeTruthy();

  // 真正离开并重开历史线程，不能只验证新对话的初始舞台。
  await page.reload();
  await page.waitForSelector('body[data-booted="1"]');
  await page.locator(`[data-chat-id="${threadId}"]`).first().click();
  await expect(page.locator("#main")).toHaveAttribute("data-view", "chat");
  await expect(permission).toBeVisible();

  await permission.click();
  await expect(permission).toHaveAttribute("aria-expanded", "true");
  await expect(page.locator('[data-approval-mode="consequential"]')).toBeFocused();
  await page.keyboard.press("End");
  await expect(page.locator('[data-approval-mode="off"]')).toBeFocused();
  await page.keyboard.press("Enter");
  await expect(permission).toContainText("自动");
  await expect(permission).toHaveAttribute("aria-expanded", "false");
  await expect(permission).toBeFocused();
  await expect(page.locator("#toast")).toContainText("下一条消息生效");
  await expect.poll(() => page.evaluate(() => localStorage.getItem("fa.approval"))).toBe("off");

  const sent = page.waitForRequest(request => request.url().endsWith("/api/chat/send")
    && request.method() === "POST");
  await ta.fill("重开后按自动权限继续");
  await ta.press("Enter");
  expect((await sent).postDataJSON().approval).toBe("off");
  await expect(page.locator(".chat-msg").last()).toContainText("离线 Mock 回复", { timeout: 20_000 });
  await expect(page.locator(".chat-tool").last()).toContainText("完成");
  await expect(page.locator(".chat-tool-approval")).toHaveCount(0);

  await permission.click();
  await expect(page.locator('[data-approval-mode="off"]')).toHaveAttribute("aria-checked", "true");
  await page.keyboard.press("Escape");
  await expect(page.locator("#approval-menu")).toBeHidden();
  await expect(permission).toBeFocused();

  await expect(page.locator("#toast")).toBeHidden();
  await permission.click();
  await expect(page.locator("#approval-menu")).toBeVisible();
  await page.setViewportSize({ width: 375, height: 800 });
  await expect(permission).toBeVisible();
  await expect(page.locator("#approval-menu")).toBeVisible();
  await expect.poll(() => page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1)).toBe(true);
  const menuBounds = await page.locator("#approval-menu").boundingBox();
  expect(menuBounds.x).toBeGreaterThanOrEqual(0);
  expect(menuBounds.x + menuBounds.width).toBeLessThanOrEqual(375);
  expect(runtimeErrors).toEqual([]);
  expect(failedResponses).toEqual([]);
});

async function approvalFor(page, title) {
  await newChat(page);
  await page.locator("#composer-ta").fill(title);
  await page.locator("#composer-ta").press("Enter");
  const card = page.locator(".chat-tool-approval");
  await expect(card).toBeVisible();
  return card;
}

test("本回合记住同时允许本次写入", async ({ page }) => {
  const card = await approvalFor(page, "允许并记住");
  const request = page.waitForRequest(r => r.url().endsWith("/tool-decision"));
  await card.locator("[data-tool-remember]").click();
  expect((await request).postDataJSON()).toMatchObject({ allow: true, remember: true });
  await expect(page.locator(".chat-tool").first()).toContainText("完成");
});

test("相同模型调用编号的两个窗口可独立拒绝和允许", async ({ page, context }) => {
  const second = await context.newPage();
  const a = await approvalFor(page, "第一个窗口");
  const b = await approvalFor(second, "第二个窗口");
  const key = card => card.locator("[data-tool-allow]").getAttribute("data-tool-approval");
  expect(await key(a)).not.toEqual(await key(b));
  await a.locator("[data-tool-deny]").click();
  await expect(a).toHaveCount(0);
  await expect(b).toBeVisible();
  await b.locator("[data-tool-allow]").click();
  await expect(second.locator(".chat-tool").first()).toContainText("完成");
});

test("审批中停止会终止服务端回合并保留未执行记录", async ({ page }) => {
  const card = await approvalFor(page, "停止等待");
  const approvalId = await card.locator("[data-tool-allow]").getAttribute("data-tool-approval");
  const stop = page.waitForResponse(r => r.url().endsWith("/stop"), { timeout: 4000 });
  await page.locator("#send.stop").click();
  const response = await stop;
  expect(response.status()).toBe(202);
  await expect(card).toHaveCount(0);
  await expect(page.locator(".chat-msg").last()).toContainText("已停止生成");
  await expect(page.locator(".chat-msg").last()).toContainText("工具调用未执行");
  const thread = response.url().slice(0, -"/stop".length);
  const state = await (await page.request.get(thread)).json();
  expect(state.messages.at(-1)).toMatchObject({ status: "cancelled" });
  const late = await page.request.post(thread + "/tool-decision", { data: { approvalId, allow: true } });
  expect(late.status()).toBe(404);
});

for (const status of [404, 503]) {
  test("审批 HTTP " + status + " 后仅在仍待批时恢复按钮", async ({ page }) => {
    const card = await approvalFor(page, "临时失败");
    await page.route("**/tool-decision", route => route.fulfill({ status, json: { error: "test" } }), { times: 1 });
    await card.locator("[data-tool-allow]").click();
    await expect(card).toContainText("请重新选择", { timeout: 4000 });
    await expect(card.locator("button:enabled")).toHaveCount(3);
    await card.locator("[data-tool-deny]").click();
    await expect(card).toHaveCount(0);
  });
}

test("审批页关闭后服务端结束等待，旧请求不再有效", async ({ page, context }) => {
  const card = await approvalFor(page, "关闭审批页");
  const approvalId = await card.locator("[data-tool-allow]").getAttribute("data-tool-approval");
  const thread = (await page.request.get("/api/chat/threads").then(r => r.json())).threads
    .find(t => t.title === "关闭审批页");
  const url = "/api/chat/threads/" + thread.id;
  await page.close();
  await expect.poll(async () => {
    const data = await (await context.request.get(url)).json();
    return data.messages.at(-1).status;
  }, { timeout: 12000 }).toBe("cancelled");
  const response = await context.request.post(url + "/tool-status", { data: { approvalId } });
  expect(await response.json()).toEqual({ pending: false });
});

test("状态查询断线只允许重新核对，不重发决定", async ({ page }) => {
  const card = await approvalFor(page, "网络中断");
  let votes = 0;
  await page.route("**/tool-decision", route => { votes++; return route.abort(); });
  await page.route("**/tool-status", route => route.abort(), { times: 1 });
  await card.locator("[data-tool-allow]").click();
  await expect(card.locator("[data-tool-allow]")).toHaveCount(0);
  await card.getByRole("button", { name: "重新核对" }).click();
  await expect(card.locator("button:enabled")).toHaveCount(3);
  expect(votes).toBe(1);
  await page.locator("#send.stop").click();
  await expect(card).toHaveCount(0);
});

test("停止请求未送达时保留原回合并允许再次停止", async ({ page }) => {
  const card = await approvalFor(page, "停止重试");
  await page.route("**/stop", route => route.fulfill({ status: 503, json: { error: "test" } }), { times: 1 });
  const stop = page.locator("#send.stop");
  await stop.click();
  await expect(stop).toBeEnabled();
  await expect(card).toBeVisible();
  await stop.click();
  await expect(page.locator(".chat-msg").last()).toContainText("已停止生成");
  await expect(card).toHaveCount(0);
});
