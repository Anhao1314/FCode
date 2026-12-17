import { test, expect } from "@playwright/test";

async function createDeliveredRun(page, request, objective = "生成产品布局验收报告") {
  const response = await request.post("/api/runs", {
    data: {
      objective, template: "general-research", approval: "off", model: "mock",
      spec: { mode: "open" },
    },
  });
  expect(response.ok()).toBeTruthy();
  const run = await response.json();
  await page.goto(`/?run=${encodeURIComponent(run.id)}`);
  await page.waitForSelector('#main[data-view="run"]', { timeout: 20000 });
  const opener = page.locator("[data-artifact-path]").first();
  await expect(opener).toBeVisible();
  return opener;
}

test("首页以 Composer 为唯一主任务，桌面折叠与各窗口尺寸均无横向溢出", async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 900 });
  await page.goto("/");
  await page.waitForSelector('body[data-booted="1"]');
  await expect(page.locator("#main")).toHaveAttribute("data-view", "empty");
  await expect(page.locator(".moonshot-title")).toHaveText("今天想完成什么？");
  await expect(page.locator("#stage-dock .composer")).toBeVisible();
  await expect(page.locator("#project-composer .project-context-button")).toBeVisible();
  await expect(page.locator(".moonshot-stage .stage-mascot .ai-avatar-mascot")).toBeVisible();
  await expect(page.locator("#tabs")).toBeHidden();
  const composer = await page.locator("#stage-dock .composer").boundingBox();
  expect(composer.width).toBeLessThanOrEqual(760.5);
  await page.locator("#sidebar-toggle").click();
  await expect(page.locator("#app")).toHaveClass(/side-collapsed/);
  await page.locator("#sidebar-toggle").click();
  for (const width of [1280, 900, 640, 375]) {
    await page.setViewportSize({ width, height: 800 });
    const metrics = await page.evaluate(() => ({
      viewport: innerWidth,
      document: document.documentElement.scrollWidth,
      input: document.querySelector("#composer-ta").getBoundingClientRect().toJSON(),
    }));
    expect(metrics.document).toBeLessThanOrEqual(metrics.viewport);
    expect(metrics.input.x).toBeGreaterThanOrEqual(0);
    expect(metrics.input.right).toBeLessThanOrEqual(width + 0.5);
  }
});

test("交付物在桌面真实分屏，可调宽且不阻断任务输入，关闭恢复焦点", async ({ page, request }) => {
  await page.setViewportSize({ width: 1440, height: 900 });
  await page.goto("/");
  await page.waitForSelector('body[data-booted="1"]');
  const opener = await createDeliveredRun(page, request);
  await opener.click();
  const workspace = page.locator(".artifact-workspace");
  await expect(workspace).toBeVisible();
  await expect(workspace).not.toHaveAttribute("aria-modal", "true");
  await expect(page.locator("body")).toHaveClass(/artifact-open/);
  await expect(page.locator("#main")).toHaveAttribute("data-view", "run");
  await expect(page.locator("#aw-source")).toBeEditable();
  let appBox = await page.locator("#app").boundingBox();
  let workspaceBox = await workspace.boundingBox();
  expect(appBox.width).toBe(840);
  expect(workspaceBox.x).toBe(840);
  expect(workspaceBox.width).toBe(600);
  await expect(page.locator(".sidebar-frame")).toBeHidden();
  expect((await page.locator("#main").boundingBox()).width).toBeGreaterThan(800);
  await page.locator("#composer-ta").fill("分屏打开时仍可补充任务指令");
  await expect(page.locator("#composer-ta")).toHaveValue("分屏打开时仍可补充任务指令");
  const separator = page.getByRole("separator", { name: "调整交付物工作区宽度" });
  await separator.focus();
  await separator.press("ArrowRight");
  await expect(separator).toHaveAttribute("aria-valuenow", "624");
  appBox = await page.locator("#app").boundingBox();
  workspaceBox = await workspace.boundingBox();
  expect(appBox.width).toBe(816);
  expect(workspaceBox.width).toBe(624);
  expect(await page.evaluate(() => localStorage.getItem("fa.artifactWidth"))).toBe("624");
  await page.locator('[data-aw="close"]').click();
  await expect(workspace).toHaveCount(0);
  await expect(page.locator("body")).not.toHaveClass(/artifact-open/);
  await expect(opener).toBeFocused();
  await expect(page.locator(".sidebar-frame")).toBeVisible();
  expect((await page.locator("#app").boundingBox()).width).toBe(1440);
});

test("窄屏交付物退化为全宽工作抽屉，工具栏可滚动且关闭可达", async ({ page, request }) => {
  await page.setViewportSize({ width: 390, height: 740 });
  await page.goto("/");
  await page.waitForSelector('body[data-booted="1"]');
  const opener = await createDeliveredRun(page, request, "生成移动端交付物");
  await opener.click();
  const workspace = page.locator(".artifact-workspace");
  await expect(workspace).toBeVisible();
  const box = await workspace.boundingBox();
  expect(box.width).toBe(390);
  await expect(page.getByRole("separator", { name: "调整交付物工作区宽度" })).toBeHidden();
  await expect(page.locator('[data-aw="close"]')).toBeInViewport();
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBe(390);
  await page.locator('[data-aw="close"]').click();
  await expect(opener).toBeFocused();
});

test("Work 与 Governance 共用外壳，设置章节导航不裁切", async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 900 });
  await page.goto("/");
  await page.waitForSelector('body[data-booted="1"]');
  await page.locator('#zone-switch [data-zone="gov"]').click();
  await expect(page.locator("#main")).toHaveAttribute("data-view", "gov");
  await expect(page.locator("#zone-switch [data-zone=work]")).toHaveAttribute("aria-pressed", "false");
  await expect(page.locator("#gov-home-title")).toBeVisible();
  await expect(page.locator(".gov-home-brand .stage-mascot .ai-avatar-mascot")).toBeVisible();
  await page.locator("#settings-mobile").click();
  await expect(page.locator("#settings-page")).toBeVisible();
  const navigation = page.locator(".setpage-nav");
  const metrics = await navigation.evaluate(element => ({
    client: element.clientWidth, scroll: element.scrollWidth,
    direction: getComputedStyle(element).flexDirection,
  }));
  expect(metrics.direction).toBe("column");
  expect(metrics.scroll).toBeLessThanOrEqual(metrics.client + 1);
  await page.locator("#settings-done").click();
  await page.locator('#zone-switch [data-zone="work"]').click();
  await expect(page.locator("#main")).toHaveAttribute("data-view", "empty");
  await expect(page.locator("#stage-dock .composer")).toBeVisible();
});
