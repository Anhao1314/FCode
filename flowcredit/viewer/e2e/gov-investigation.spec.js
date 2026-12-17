import {test,expect} from "@playwright/test";
import { openAuditView } from "./open-audit.js";
import {join} from "node:path";
const evidence=process.env.FCODE_GOV_UI_EVIDENCE;
async function open(page){
 await page.goto("/");
 await page.waitForSelector('body[data-booted="1"]');
 await page.locator('#zone-switch [data-zone="gov"]').click();
 await openAuditView(page, { targets: true });
 await expect(page.locator("#gov-summary .gov-target-head")).toBeVisible();
}
test("investigation search, selected evidence, form stability and responsive widths",async({page})=>{
 const errors=[];page.on("pageerror",e=>errors.push(e.message));
 await open(page);
 const target=page.locator("#gov-target-search");
 await target.fill("impossible-unique-target");
 await expect(page.locator("#gov-target-results")).toContainText("没有匹配目标");
 await expect(page.locator("#gov-summary .gov-target-head")).toBeVisible();
 await target.fill("");
 const row=page.locator("#gov-findings-list [data-gov-finding]").first();
 await row.click();
 await expect(page.locator(".gov-investigation-context")).toContainText("目标级证据");
 await expect(page.locator(".gov-shadow-panel")).toBeVisible();
 const box=page.locator(".gov-fix-box");
 if(await box.count()){
  await box.locator("summary").click();
  await box.locator(".gov-fix-patch").fill("draft for local test");
  await page.locator('[data-gov-sev="high"]').click();
  await expect(box).toHaveAttribute("open","");
  await expect(box.locator(".gov-fix-patch")).toHaveValue("draft for local test");
  await page.locator('[data-gov-sev="all"]').click();
  await box.locator("summary").click();
 }
 await page.setViewportSize({width:1600,height:1000});
 await page.locator(".gov-wb-header").scrollIntoViewIfNeeded();
 if(evidence)await page.screenshot({path:join(evidence,"investigation-light.png"),animations:"disabled",fullPage:true});
 await page.locator("#theme-toggle").click();
 if(evidence)await page.screenshot({path:join(evidence,"investigation-dark.png"),animations:"disabled",fullPage:true});
 for(const width of [1440,1024,768,375]){
  await page.setViewportSize({width,height:900});
  await expect.poll(()=>page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1)).toBe(true);
  // 断点切换是重排：等详情卡拿到当前断点的最终宽度再量，否则读到的
  // 是切换瞬间的过渡值（375 档单列布局下会读成 ~202px）。
  let dims;
  await expect.poll(async () => {
    dims = await page.locator(".gov-detail-card").evaluate(e=>({width:e.clientWidth,scroll:e.scrollWidth}));
    return dims.width;
  }, { message: `${width}px 下详情卡应有当前断点的稳定宽度` }).toBeGreaterThan(240);
  expect(dims.width).toBeGreaterThan(240);
  expect(dims.scroll).toBeLessThanOrEqual(dims.width+2);
  const poc=page.locator(".gov-fevidence .at-ftitle").first();
  if(await poc.count())expect(await poc.evaluate(e=>e.clientWidth)).toBeGreaterThanOrEqual(80);
 }
 await page.locator(".gov-detail-card").scrollIntoViewIfNeeded();
 if(evidence)await page.screenshot({path:join(evidence,"investigation-mobile.png"),animations:"disabled"});
 expect(errors).toEqual([]);
});
test("switching target clears old actionable detail; failed acceptance is unknown",async({page})=>{
 await open(page);
 await page.locator("#gov-findings-list [data-gov-finding]").first().click();
 const dir=await page.locator(".gov-target-item.active").getAttribute("data-gov-target-dir");
 let release;const gate=new Promise(r=>release=r);let started=false;
 await page.route("**/api/audit/bundle/"+encodeURIComponent(dir),async route=>{started=true;await gate;await route.continue();});
 await page.route("**/api/audit/acceptance/"+encodeURIComponent(dir),route=>route.fulfill({status:503,json:{}}));
 await page.locator(".gov-target-item.active").click();
 await expect.poll(()=>started).toBe(true);
 await expect(page.locator("#gov-summary")).toContainText("正在读取调查记录");
 await expect(page.locator(".gov-detail-card")).toHaveCount(0);
 release();
 await page.locator("#gov-findings-list [data-gov-finding]").first().click();
 await expect(page.locator(".at-acceptance")).toContainText("验收记录读取失败");
 await expect(page.locator(".at-acceptance")).not.toContainText("没有 DefectCase");
});
