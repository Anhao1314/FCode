import { test, expect } from "@playwright/test";
import { openAuditView, openNewAuditForm } from "./open-audit.js";

/* 分区历史（Kimi 式）：Work 区显示对话/任务历史，Governance 区显示
   治理历史；两套互斥显隐（body[data-zone]）。团队运行回 Bot 详情，审计记录进审计台。 */

test("分区历史:Work 显示对话段,Governance 显示治理历史并深链审计台", async ({ page }) => {
  await page.goto("/");
  await page.waitForSelector('body[data-booted="1"]');
  // Work 区：对话段可见，治理历史隐藏
  await expect(page.locator("#chat-chats")).toBeVisible();
  await expect(page.locator("#gov-history")).toBeHidden();
  await expect(page.locator("body")).toHaveAttribute("data-zone", "work");

  // 切 Governance：治理历史出现，对话/任务段隐藏
  await page.locator('#zone-switch [data-zone="gov"]').click();
  await expect(page.locator("#main")).toHaveAttribute("data-view", "gov");
  await expect(page.locator("body")).toHaveAttribute("data-zone", "gov");
  await expect(page.locator("#gov-history")).toBeVisible();
  await expect(page.locator("#chat-chats")).toBeHidden();
  await expect(page.locator("#chat-tasks")).toBeHidden();
  // 治理区默认是对话面：composer 可见，审计台通过侧栏入口进入。
  await expect(page.locator("#gov-dialog-stream")).toBeVisible();
  await expect(page.locator("#gov-stage-dock .composer")).toBeVisible();
  await expect(page.locator("#composer-ta")).toBeVisible();
  await openAuditView(page);
  await expect(page.locator("#main")).toHaveAttribute("data-view", "audit");
  // 新建审计的入口收在顶栏「新建审计」折叠区：展开后目标输入框必须可用。
  await expect(await openNewAuditForm(page)).toBeVisible();
  await expect(page.locator("#composer-ta")).toBeHidden();
  // 回对话面走区落地（对话行已清理）：Governance 区按钮落地即对话
  await page.locator('.zone-btn[data-open="gov"]').click();
  await expect(page.locator("#gov-dialog-stream")).toBeVisible();
  await expect(page.locator("#gov-stage-dock .composer")).toBeVisible();
  await expect(page.locator("#composer-ta")).toBeVisible();

  // 审计记录行 → 治理对话右侧的调查分栏选中该目标（发现表 + 详情，可继续处置/派修复）。
  // 独立审计视图只留给深链 #/audit；从治理区点历史行不再跳走。
  // 选一条有发现的记录：0 发现的 artifact 目标不会渲染处置控件。
  const row = page.locator("#gov-history [data-gov-hist]")
    .filter({ hasNotText: "0 发现" }).first();
  await expect(row).toBeVisible({ timeout: 10_000 });
  await expect(page.locator("#gov-history")).toContainText("审计记录");
  await row.click();
  const pane = page.locator("#gov-audit-pane");
  await expect(pane).toBeVisible({ timeout: 10_000 });
  await expect(page.locator("#main")).toHaveAttribute("data-view", "gov");
  await expect(pane.locator(".gov-target-head")).toBeVisible({ timeout: 10_000 });
  await expect(page.locator("#composer-ta")).toBeVisible();
  // 发现表一行 → 分栏内详情（证据引用 + 处置）
  const findingRow = pane.locator("[data-gov-finding]").first();
  await expect(findingRow).toBeVisible({ timeout: 10_000 });
  await findingRow.click();
  const detail = pane.locator(".gov-detail-card");
  await expect(detail).toBeVisible();
  await expect(detail.locator(".gov-disp")).toBeVisible();
  // 分栏里没有证据与签名链（那属于独立审计视图）：「展开证据」必须真的把
  // 操作员带到审计视图并选中同一条发现，而不是点完没有反应。
  await detail.locator("[data-gov-evidence-jump]").click();
  await expect(page.locator("#main")).toHaveAttribute("data-view", "audit");
  await expect(page.locator("#gov-detail-host .gov-detail-card")).toBeVisible({ timeout: 10_000 });
  await expect(page.locator("#gov-audit-evidence")).toBeVisible();
  // 回治理对话面，分栏仍可关闭。
  await page.locator('.zone-btn[data-open="gov"]').click();
  await expect(page.locator("#gov-dialog-stream")).toBeVisible();
  if (await pane.isVisible()) {
    await pane.locator("[data-gov-pane-close]").click();
  }
  await expect(pane).toBeHidden();
  // 审计台已移出侧栏（改成治理对话右侧分栏），独立视图由深链进入。
  await expect(page.locator('#gov-surface-nav [data-open="audit"]')).toHaveCount(0);

  // 回 Work：对话段恢复，治理历史隐藏
  await page.locator('#zone-switch [data-zone="work"]').click();
  await expect(page.locator("#main")).toHaveAttribute("data-view", "empty");
  await expect(page.locator("body")).toHaveAttribute("data-zone", "work");
  await expect(page.locator("#chat-chats")).toBeVisible();
  await expect(page.locator("#gov-history")).toBeHidden();
});
