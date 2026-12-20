import {test, expect} from "@playwright/test";

test("治理对话默认自然语言：无命令菜单，新会话忽略迟到响应", async ({page}) => {
  const errors = [];
  page.on("pageerror", error => errors.push(error.message));
  await page.goto("/");
  await page.waitForSelector('body[data-booted="1"]');
  await page.locator('#zone-switch [data-zone="gov"]').click();
  const ta = page.locator("#composer-ta"), send = page.locator("#send");
  await expect(ta).toBeVisible();
  await expect(page.locator("#gov-command-toggle")).toHaveCount(0);
  await expect(page.locator("#gov-command-menu")).toBeHidden();
  await expect(ta).toHaveAttribute("placeholder", /直接描述你想治理什么/);
  await expect(page.locator(".gov-action-grid .gov-cmd")).toHaveCount(3);
  await expect(page.locator(".gov-action-grid")).not.toContainText("/挖洞");

  let release;
  const gate = new Promise(resolve => { release = resolve; });
  let requested = false;
  await page.route("**/api/gov/chat/send", async route => {
    requested = true;
    await gate;
    await route.fulfill({
      status: 200, contentType: "text/event-stream",
      body: 'event: done\ndata: {"type":"done"}\n\n',
    });
  });

  await ta.fill("帮我审计这个仓库");
  await expect(send).toBeEnabled();
  await ta.press("Enter");
  await expect.poll(() => requested).toBe(true);
  await expect(page.locator("#gov-dialog-stream .chat-msg.user")).toContainText("帮我审计这个仓库");
  await expect(send).toHaveClass(/stop/);

  await page.locator("#gov-new-dialog").click();
  release();
  await expect(page.locator("#gov-home-title")).toBeVisible();
  await page.waitForTimeout(300);
  await expect(page.locator(".gov-entry.console")).toHaveCount(0);

  await page.locator('#zone-switch [data-zone="work"]').click();
  await expect(page.locator("#gov-composer-tools")).toBeHidden();
  await page.locator('#zone-switch [data-zone="gov"]').click();
  await page.setViewportSize({width: 375, height: 812});
  await ta.fill("帮我复核最近一次审计");
  await expect.poll(() => page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1)).toBe(true);
  expect(errors).toEqual([]);
});

test("团队派活默认自然语言：模型接口收到原文并切回治理对话", async ({page}) => {
  await page.goto("/");
  await page.waitForSelector('body[data-booted="1"]');
  await page.locator('#zone-switch [data-zone="gov"]').click();
  await page.locator('#gov-surface-nav [data-gov-mode="team"]').click();
  await page.locator('[data-gov-team-tab="dispatch"]').click();
  await expect(page.locator("#gov-bot-intent-input")).toBeVisible();
  await expect(page.locator("#gov-bot-select")).toBeHidden();
  let sent = null;
  await page.route("**/api/gov/chat/send", async route => {
    sent = route.request().postDataJSON();
    await route.fulfill({
      status: 200, contentType: "text/event-stream",
      body: 'event: start\ndata: {"type":"start","thread_id":"t-intent","user":{"id":"u1"},"assistant_id":"a1"}\n\nevent: done\ndata: {"type":"done"}\n\n',
    });
  });
  await page.locator("#gov-bot-intent-input").fill("帮我审计 https://example.org/demo");
  await page.locator("#gov-bot-intent button[type=submit]").click();
  await expect.poll(() => sent && sent.text).toBe("帮我审计 https://example.org/demo");
  await expect(page.locator('#main')).toHaveAttribute("data-view", "gov");
  await expect(page.locator("#gov-dialog-stream .chat-msg.user")).toContainText("帮我审计 https://example.org/demo");
});

test("旧斜杠命令保留兼容且并发请求保持顺序", async ({page}) => {
  await page.goto("/");
  await page.waitForSelector('body[data-booted="1"]');
  await page.locator('#zone-switch [data-zone="gov"]').click();
  const ta = page.locator("#composer-ta");
  let release;
  const gate = new Promise(resolve => { release = resolve; });
  let started = false;
  await page.route("**/api/review-profile", async route => {
    started = true;
    await gate;
    await route.fulfill({status: 200, json: {counts: {}, recent: []}});
  });
  await page.route("**/api/audit/chain/mock-audit", route => route.fulfill({
    status: 200, json: {chain_intact: true, verification: "kernel", events: []},
  }));
  await ta.fill("/判断");
  await ta.press("Enter");
  await ta.press("Enter");
  await expect.poll(() => started).toBe(true);
  await ta.fill("/链 mock-audit");
  await ta.press("Enter");
  await expect(page.locator(".gov-entry.user")).toHaveCount(2);
  await expect(page.locator(".gov-entry.console").nth(0)).toContainText("正在读取判断记录");
  await expect(page.locator(".gov-entry.console").nth(1)).not.toContainText("正在读取证据链");
  release();
  await expect(page.locator(".gov-entry.console").nth(0)).not.toContainText("正在读取判断记录");
});
