import { test, expect } from "@playwright/test";

/* 进化台：候选 Genome 的隔离评测、人工晋级与回滚。
   运行走离线 deterministic arena，不需要任何模型额度。 */

test("进化台：运行一代 → 待晋级 → 晋级 → 回滚", async ({ page }) => {
  await page.goto("/");
  await page.waitForSelector('body[data-booted="1"]');
  await page.locator('#zone-switch [data-zone="gov"]').click();
  await page.locator('#gov-surface-nav [data-gov-mode="evolution"]').click();
  await expect(page.locator("#main")).toHaveAttribute("data-view", "gov");
  await expect(page.locator(".evo-active-line b")).toHaveText("baseline");

  const run = page.locator("[data-evo-demo]");
  await expect(run).toBeVisible();
  await run.click();

  await expect(page.locator(".evo-receipt")).toHaveCount(3, { timeout: 30_000 });
  await expect(page.locator(".evo-active-line b")).toHaveText("baseline");
  await expect(page.locator("[data-evo-promote]")).toHaveCount(1);
  await expect(page.locator(".evo-chain")).toContainText(/链完整/);

  await page.locator("[data-evo-promote]").click();
  await expect(page.locator(".evo-active-line b")).toHaveText("candidate-boundary-edit", { timeout: 15_000 });
  await expect(page.locator(".evo-receipt.is-active .evo-pill")).toHaveText("实验室生效");
  await expect(page.locator("[data-evo-promote]")).toHaveCount(0);

  await page.locator("[data-evo-rollback]").click();
  await expect(page.locator(".evo-active-line b")).toHaveText("baseline", { timeout: 15_000 });
  await expect(page.locator("[data-evo-promote]")).toHaveCount(1);
});
