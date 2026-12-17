import { test, expect } from "@playwright/test";

test("Work 交付复核绑定原件、保留复核历史与独立对话", async ({page, request}) => {
  const errors = [];
  page.on("pageerror", error => errors.push(error.message));
  const res = await request.post("/api/runs", {data:{
    objective:"生成交付复核报告", template:"general-research", approval:"off", model:"mock", spec:{mode:"open"}
  }});
  expect(res.ok()).toBeTruthy();
  const {id} = await res.json();
  await page.goto("/?run=" + id);
  const enter = page.locator('[data-case-open="' + id + '"]').first();
  await expect(enter).toBeVisible();
  await enter.click();
  const card = page.locator(".gov-case");
  await expect(card).toHaveAttribute("data-case-id", id);
  await expect(card).toContainText("事件链与任务记录一致");
  await expect(card).toContainText("摘要相符");
  await expect(card).toContainText("最近 1 次");
  await card.locator("[data-recheck]").click();
  await expect(card).toContainText("最近 2 次");
  if (process.env.FCODE_CASE_PROOF) await card.screenshot({path:process.env.FCODE_CASE_PROOF});
  const input = page.locator("#composer-ta");
  await input.fill("请复述这个交付的核验步骤");
  const sent = page.waitForResponse(r => r.url().includes("/api/gov/chat/threads/") && r.request().method() === "GET");
  await input.press("Enter");
  expect((await sent).ok()).toBeTruthy();
  await page.goto("/");
  await page.locator('#zone-switch [data-zone="gov"]').click();
  await page.locator("[data-case-list] summary").click();
  await page.locator('[data-case-rows] [data-case-open="' + id + '"]').click();
  await expect(card).toContainText("最近 2 次");
  await expect(page.locator("#gov-dialog-stream")).toContainText("请复述这个交付的核验步骤");
  await page.setViewportSize({width:375,height:812});
  await expect.poll(() => card.evaluate(el=>el.scrollWidth <= el.clientWidth + 1)).toBe(true);
  expect(errors).toEqual([]);
});

test("切换页面后迟到的复核响应不能覆盖新对话", async ({page, request}) => {
  const res = await request.post("/api/runs", {data:{
    objective:"生成延迟复核报告", template:"general-research", approval:"off", model:"mock", spec:{mode:"open"}
  }});
  const {id} = await res.json();
  let release;
  const gate = new Promise(resolve => {release = resolve;});
  let started = false;
  await page.route("**/api/gov/cases", async route => {
    const response = await route.fetch();
    started = true;
    await gate;
    await route.fulfill({response});
  });
  await page.goto("/?run=" + id);
  await page.locator('[data-case-open="' + id + '"]').first().click();
  await expect.poll(()=>started).toBe(true);
  await page.locator('#zone-switch [data-zone="gov"]').click();
  const received = page.waitForResponse(r => r.url().endsWith("/api/gov/cases"));
  release();
  await received;
  await expect(page.locator("#gov-home-title")).toBeVisible();
  await expect(page.locator(".gov-case")).toHaveCount(0);
});
