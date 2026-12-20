import {test,expect} from "@playwright/test";
import { openAuditView } from "./open-audit.js";
import {join} from "node:path";
const evidence=process.env.FCODE_GOV_UI_EVIDENCE;
test("wide investigation layout, keyboard return, reduced motion and readable evidence",async({page})=>{
 const errors=[];page.on("pageerror",e=>errors.push(e.message));
 await page.emulateMedia({reducedMotion:"reduce"});
 await page.setViewportSize({width:1920,height:1080});
 await page.goto("/");await page.waitForSelector('body[data-booted="1"]');
 await page.locator('#zone-switch [data-zone="gov"]').click();
 const ta=page.locator("#composer-ta");
 await expect(ta).toHaveAttribute("placeholder",/直接描述你想治理什么/);
 await expect(page.locator("#gov-command-toggle")).toHaveCount(0);
 await ta.fill("帮我审计这个仓库");await expect(page.locator("#send")).toBeEnabled();
 await ta.focus();await expect(ta).toBeFocused();
 if(evidence)await page.screenshot({path:join(evidence,"polish-home-light.png"),animations:"disabled"});
 await openAuditView(page);
 await expect(page.locator("#gov-summary .gov-target-head")).toBeVisible();
 const row=page.locator("[data-gov-finding]").first();
 await row.click();
 // 1920 宽下的调查布局：目标列不再是常驻第三栏（收进了顶栏浮层），
 // 列表与详情两栏并排、顶对齐，各自守住最小可读宽度。
 const layout=page.locator("#main[data-view='audit'] .gov-wb-layout");
 await expect(layout).toBeVisible();
 const sizes=await layout.evaluate(e=>{
  const b=e.querySelector(".gov-wb-list").getBoundingClientRect(),c=e.querySelector(".gov-wb-detail").getBoundingClientRect();
  return {b:b.width,c:c.width,bx:b.x,cx:c.x,by:b.y,cy:c.y};
 });
 expect(sizes.bx).toBeLessThan(sizes.cx);
 expect(Math.abs(sizes.by-sizes.cy)).toBeLessThan(20);
 expect(sizes.b).toBeGreaterThan(340);expect(sizes.c).toBeGreaterThan(320);
 // 目标选择器仍在顶栏；浮层展开时覆盖内容，不挤动两栏布局。
 await expect(page.locator("[data-gov-targets-toggle]")).toBeVisible();
 const before=await layout.evaluate(e=>e.querySelector(".gov-wb-list").getBoundingClientRect().width);
 await page.locator("[data-gov-targets-toggle]").click();
 await expect(page.locator("#gov-audit-targets")).toBeVisible();
 const after=await layout.evaluate(e=>e.querySelector(".gov-wb-list").getBoundingClientRect().width);
 expect(Math.abs(after-before)).toBeLessThan(2);
 await page.locator("[data-gov-targets-toggle]").click();
 await expect(page.locator("#gov-audit-targets")).toBeHidden();
 await page.locator(".gov-detail-close").click();await expect(row).toBeFocused();
 await row.click();
 await page.locator(".gov-wb-header").scrollIntoViewIfNeeded();
 if(evidence)await page.screenshot({path:join(evidence,"polish-audit-wide.png"),animations:"disabled"});
 await page.locator("#theme-toggle").click();
 if(evidence)await page.screenshot({path:join(evidence,"polish-audit-dark.png"),animations:"disabled"});
 await page.setViewportSize({width:375,height:812});
 await page.locator(".at-chain .at-secondary-summary").click();
 await expect(page.locator(".at-chain-detail").first()).toBeVisible();
 await expect.poll(()=>page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1)).toBe(true);
 if(evidence)await page.screenshot({path:join(evidence,"polish-chain-mobile.png"),animations:"disabled"});
 expect(errors).toEqual([]);
});
