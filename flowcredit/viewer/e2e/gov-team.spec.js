import { test, expect } from "@playwright/test";
import { openAuditView, openTeamTab } from "./open-audit.js";

/* Phase A 治理团队：花名册 → 派活给审计员 → 团队频道完成 →
   复核员验链 → 从消息回审计台。 */

test("治理团队:审计员扫描、复核员验链、消息回审计台", async ({ page }) => {
  await page.goto("/");
  await page.waitForSelector('body[data-booted="1"]');
  await page.locator('#zone-switch [data-zone="gov"]').click();

  // 对话 /挖洞 与团队共用同一条运行流：作业卡完成后可定位到频道同一张卡
  await page.locator("#composer-ta").fill("/挖洞 fixtures/demo-target");
  await page.locator("#composer-ta").press("Enter");
  const dialogJob = page.locator("#gov-dialog-stream .gov-job");
  await expect(dialogJob).toContainText("完成", { timeout: 90_000 });
  await expect(dialogJob.locator(".gov-run-source")).toHaveText("对话");
  await expect(dialogJob.locator("[data-gov-run-focus]")).toBeVisible();
  // P2:新会话空态展示最近运行，点行可直接定位到频道同一条 run
  // （新首页把它收进「最近运行」折叠区：默认收起，展开后行必须可用）
  await page.locator("#gov-new-dialog").click();
  const recentBox = page.locator("#gov-dialog-stream details.gov-recent-details");
  await expect(recentBox).toBeVisible({ timeout: 10_000 });
  if (!(await recentBox.evaluate(el => el.open))) await recentBox.locator(":scope > summary").click();
  const recent = recentBox.locator(".gov-recent-row", { hasText: "demo-target" }).first();
  await expect(recent).toBeVisible({ timeout: 10_000 });
  await expect(recent.locator(".gov-run-source")).toHaveText("对话");
  await recent.click();
  await expect(page.locator("#gov-team-channel")).toBeVisible({ timeout: 15_000 });
  const manualMessage = page.locator("#gov-team-channel .gov-bot-message")
    .filter({ has: page.locator(".gov-run-source", { hasText: "对话" }) }).first();
  await expect(manualMessage).toBeVisible({ timeout: 15_000 });
  await expect(manualMessage).toContainText("demo-target");

  await page.locator('[data-gov-mode="team"]').click();

  await expect(page.locator("#gov-team-roster .gov-bot-card")).toHaveCount(3);
  await expect(page.locator("#gov-team-summary")).toContainText("常驻角色");
  await expect(page.locator("#gov-team-summary")).toContainText("累计运行");
  await expect(page.locator("#gov-team-summary")).toContainText("常驻角色不代表实时在线端点");
  await expect(page.locator('#gov-team-roster .gov-agent-avatar[data-ai-state]')).toHaveCount(3);
  await expect(page.locator('#gov-team-roster [data-agent-role="auditor"]')).toHaveCount(1);
  await expect(page.locator('#gov-team-roster [data-agent-role="verifier"]')).toHaveCount(1);
  await expect(page.locator('#gov-team-roster [data-agent-role="analyst"]')).toHaveCount(1);
  await expect(page.locator('#gov-team-roster .gov-agent-avatar .ai-avatar-body')).toHaveCount(3);
  await expect(page.locator('#gov-team-roster .ai-eye')).toHaveCount(6);
  const bodies = await page.locator('#gov-team-roster .gov-agent-avatar')
    .evaluateAll(els => els.map(el => el.style.getPropertyValue("--mascot-body")));
  expect(new Set(bodies).size).toBe(3);
  await expect(page.locator(".composer-wrap")).toBeHidden();

  // 审计员：目标路径 → 团队频道出现运行消息并完成
  // （派活表单收在分段控件的「派活」段：先选中，表单才展开）
  await openTeamTab(page, "dispatch");
  await page.locator("details.gov-bot-manual summary").click();
  await page.locator("#gov-bot-select").selectOption("auditor");
  await page.locator("#gov-bot-target").fill("fixtures/demo-target");
  await page.locator("#gov-bot-dispatch button[type=submit]").click();
  // 实时状态：切回「常驻角色」段，同款球体头像不变，状态灯与呼吸环进入 thinking。
  await openTeamTab(page, "roster");
  const activeAvatar = page.locator('#gov-team-roster .gov-agent-avatar[data-ai-state="thinking"]').first();
  await expect(activeAvatar).toBeVisible({ timeout: 15_000 });
  await expect(activeAvatar.locator(".ai-avatar-body")).toBeVisible();
  await expect(activeAvatar.locator(".gov-agent-status-dot")).toBeVisible();
  await expect(activeAvatar.locator(".ai-avatar-ring")).toBeVisible();
  const auditorMessage = page.locator("#gov-team-channel .gov-bot-message", { hasText: "审计员" }).last();
  await expect(auditorMessage).toBeVisible({ timeout: 15_000 });
  await expect(auditorMessage).toContainText("完成", { timeout: 90_000 });
  await expect(auditorMessage).toContainText("发现");
  await expect(auditorMessage.locator("[data-gov-hist]")).toBeVisible();
  // 侧栏治理历史只剩审计记录——团队运行收进右上侧栏的频道流里
  await expect(page.locator("#gov-history")).not.toContainText("团队运行", { timeout: 12_000 });
  await expect(page.locator("#gov-history")).toContainText("审计记录");

  // 教一次：从完成的运行生成技能，进入 Bot 详情；保存预算设置
  await auditorMessage.locator("[data-gov-skill-run]").click();
  await expect(page.locator("#gov-bot-detail-host")).toBeVisible({ timeout: 10_000 });
  await expect(page.locator("#gov-bot-detail-host .gov-skill-row")).toHaveCount(1);
  await expect(page.locator("#gov-bot-detail-host")).toContainText("审计员");
  await expect(page.locator('#gov-bot-detail-host .ai-avatar[data-ai-state]').first()).toBeVisible();
  await page.locator("#gov-bot-daily-limit").fill("5");
  await page.locator("#gov-bot-settings-form button[type=submit]").click();
  await expect(page.locator("#gov-bot-daily-limit")).toHaveValue("5", { timeout: 10_000 });
  await page.locator("[data-gov-bot-back]").click();
  await expect(page.locator("#gov-team-roster .gov-bot-card")).toHaveCount(3);

  // 复核员：留空目标 = 最新一次 bundle
  await openTeamTab(page, "dispatch");
  await page.locator("details.gov-bot-manual summary").click();
  await page.locator("#gov-bot-select").selectOption("verifier");
  await page.locator("#gov-bot-target").fill("");
  await page.locator("#gov-bot-dispatch button[type=submit]").click();
  const verifierMessage = page.locator("#gov-team-channel .gov-bot-message", { hasText: "复核员" }).last();
  await expect(verifierMessage).toBeVisible({ timeout: 15_000 });
  await expect(verifierMessage).toContainText("完成", { timeout: 30_000 });
  await expect(verifierMessage).toContainText("链完整");

  // 复核消息 → 调查分栏（治理区内就地打开；独立审计视图只留深链）
  await verifierMessage.locator("[data-gov-hist]").click();
  const verifyPane = page.locator("#gov-audit-pane");
  await expect(verifyPane).toBeVisible({ timeout: 10_000 });
  await expect(verifyPane.locator(".gov-target-head")).toBeVisible({ timeout: 10_000 });
  await expect(verifyPane.locator("[data-gov-finding]").first()).toBeVisible();
});

test("子代理详情与审计台不残留团队频道上下文", async ({ page }) => {
  await page.goto("/");
  await page.waitForSelector('body[data-booted="1"]');
  await page.locator('#zone-switch [data-zone="gov"]').click();
  await page.locator('[data-gov-mode="team"]').click();
  await expect(page.locator("#gov-team-roster .gov-bot-card")).toHaveCount(3);
  await expect(page.locator("#gov-team-channel")).toBeVisible();

  await page.locator('.gov-bot-card[data-bot-id="auditor"] [data-gov-bot-open]').click();
  await expect(page.locator("#gov-bot-detail-host .gov-bot-detail-head")).toBeVisible();
  await expect(page.locator(".rail")).toHaveAttribute("aria-hidden", "true");
  await expect(page.locator(".rail-kicker")).toHaveText("任务详情");
  await expect(page.locator("#gov-team-channel")).toHaveCount(0);

  await page.locator("[data-gov-bot-back]").click();
  await expect(page.locator("#gov-team-channel")).toBeVisible();
  await openAuditView(page);
  await expect(page.locator("#gov-summary .gov-target-head")).toBeVisible();
  await expect(page.locator(".rail")).toHaveAttribute("aria-hidden", "true");
  await expect(page.locator("#gov-team-channel")).toHaveCount(0);
});

test("治理团队:900px 与 375px 抽屉导航、频道与控制台无横向溢出", async ({ page }) => {
  for (const width of [900, 375]) {
    await page.setViewportSize({ width, height: 900 });
    await page.goto("/");
    await page.waitForSelector('body[data-booted="1"]');
    await page.locator("#workspace-menu").click();
    await page.locator('#zone-switch [data-zone="gov"]').click();
    await expect(page.locator(".sidebar")).toHaveAttribute("aria-hidden", "true");

    await page.locator("#workspace-menu").click();
    await page.locator('[data-gov-mode="team"]').click();
    await expect(page.locator(".sidebar")).toHaveAttribute("aria-hidden", "true");
    await expect(page.locator("#gov-team-roster .gov-bot-card")).toHaveCount(3);
    await expect(page.locator("#tb-title")).toHaveText("治理团队");
    await expect(page.locator("#task-rail")).toHaveAttribute("aria-label", "团队频道");
    await expect(page.locator("#gov-team-channel")).toBeHidden();
    await expect(page.locator(".rail")).toHaveAttribute("aria-hidden", "true");
    await expect(page.locator("#gov-team-roster")).toBeVisible();
    await expect(page.locator("#rail-toggle")).toBeVisible();
    await page.locator("#rail-toggle").click();
    await expect(page.locator("#gov-team-channel")).toBeVisible();
    await page.locator(".rail-close").click();
    await expect(page.locator(".rail")).toHaveAttribute("aria-hidden", "true");
    await expect(page.locator("#rail-toggle")).toBeFocused();
    await expect.poll(() => page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1)).toBe(true);

    await page.locator("#workspace-menu").click();
    await page.locator('[data-gov-mode="dialog"]').click();
    await expect(page.locator(".sidebar")).toHaveAttribute("aria-hidden", "true");
    // 治理对话已并入首页：空对话面 = 首页外壳（标识 + 标题 + 命令胶囊）。
    await expect(page.locator("#gov-home-shell .stage-mascot .ai-avatar-mascot")).toBeVisible();
    await expect(page.locator("#gov-home-shell #gov-home-title")).toHaveText("今天要治理什么？");
    await expect(page.locator("#gov-dialog-stream .gov-action-grid .gov-cmd")).toHaveCount(3);
    await expect(page.locator("#composer-ta")).toBeVisible();
    await expect.poll(() => page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1)).toBe(true);
  }
});
