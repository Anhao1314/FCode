import { test, expect } from "@playwright/test";
import { openAuditView } from "./open-audit.js";

/* 审计台（合并后的发现复核面）：目标聚合、发现表、证据详情、签名链徽章、
   操作员处置与深链。审计数据来自 E2E 隔离副本（globalSetup 复制
   work/audit），处置写的是副本，不碰本机账本。 */

async function openAudit(page) {
  await page.goto("/");
  await page.waitForSelector('body[data-booted="1"]');
  await page.locator('.zone-btn[data-zone="gov"]').click();
  await openAuditView(page, { targets: true });
  await expect(page.locator("#main")).toHaveAttribute("data-view", "audit");
  // 审计台已移出侧栏：独立视图由深链进入，侧栏不再点亮任何审计入口。
  await expect(page.locator('#gov-surface-nav [data-open="audit"]')).toHaveCount(0);
  await expect(page.locator("#gov-audit-targets .gov-target-item").first())
    .toBeVisible({ timeout: 15_000 });
}

test("目标聚合 → 发现表 → 签名链徽章", async ({ page }) => {
  await openAudit(page);
  // 同一目标只出现一行；默认选中最新 bundle。
  await expect(page.locator("#gov-audit-targets .gov-target-item.active")).toHaveCount(1);
  await expect(page.locator("#gov-summary .gov-target-head")).toBeVisible();
  await expect(page.locator("#gov-findings-list [data-gov-finding]").first()).toBeVisible();
  await expect(page.locator("#chain-badge")).toContainText(/链完整|链断裂/);
  await expect(page).toHaveURL(/#\/audit\/.+/);
});

test("首屏先给目标与发现；选中后发现详情与证据在右侧", async ({ page }) => {
  await openAudit(page);
  const row = page.locator("#gov-findings-list [data-gov-finding]").first();
  await row.click();
  const detail = page.locator("#gov-detail-host .gov-detail-card");
  await expect(detail).toBeVisible();
  await expect(detail.locator(".gov-disp")).toBeVisible();
  const evidence = page.locator("#gov-audit-evidence");
  await expect(evidence).toBeVisible();
  await expect(evidence).toContainText("证据与链");
  await expect(evidence.locator(".at-chain")).toBeVisible();
  await expect(evidence.locator(".at-chain-list")).toBeHidden();
  await evidence.locator(".at-chain .at-secondary-summary").click();
  await expect(evidence.locator(".at-chain-list")).toBeVisible();
});

test("操作员处置：选择后即时落链并显示已记录", async ({ page }) => {
  await openAudit(page);
  await page.locator("#gov-findings-list [data-gov-finding]").first().click();
  const select = page.locator("#gov-detail-host .gov-disp").first();
  await expect(select).toBeVisible({ timeout: 15_000 });
  await select.selectOption("accepted_risk");
  await expect(page.locator("#gov-detail-host .gov-disp-status")).toHaveText("已记录", { timeout: 15_000 });
});

test("#/audit/<dir> 深链直达；无效包自愈回审计根", async ({ page }) => {
  await openAudit(page);
  const first = page.locator("#gov-audit-targets [data-gov-target-dir]").first();
  const dir = await first.getAttribute("data-gov-target-dir");

  await page.goto(`/#/audit/${dir}`);
  await expect(page.locator("#main")).toHaveAttribute("data-view", "audit");
  await expect(page.locator("#gov-audit-targets .gov-target-item.active")).toHaveCount(1, { timeout: 15_000 });
  await expect(page.locator("#gov-summary .gov-target-head")).toBeVisible();

  await page.goto("/#/audit/no-such-bundle-e2e");
  await expect(page).toHaveURL(/#\/audit$/);
  await expect(page.locator("#gov-audit-targets .gov-target-item.active")).toHaveCount(0);
  await expect(page.locator("#gov-summary")).toContainText("调查记录读取失败");
});

test("发现详情在窄屏无横向溢出", async ({ page }) => {
  await openAudit(page);
  await page.locator("#gov-findings-list [data-gov-finding]").first().click();
  await expect(page.locator("#gov-detail-host .gov-detail-card")).toBeVisible();
  for (const width of [375, 768, 1024, 1440]) {
    await page.setViewportSize({ width, height: 900 });
    await expect.poll(() => page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1), {
      message: `${width}px 不应出现横向溢出`,
    }).toBe(true);
  }
});
