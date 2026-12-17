import { test, expect } from "@playwright/test";
import { openAuditView } from "./open-audit.js";
import { join } from "node:path";
const evidence = process.env.FCODE_GOV_UI_EVIDENCE;
test("Governance uses isolated theme, compact composer and expandable scope",async({page})=>{
 const errors=[];page.on("pageerror",e=>errors.push(e.message));
 await page.goto("/");await page.waitForSelector('body[data-booted="1"]');
 const colors=()=>page.evaluate(()=>["--canvas","--panel","--accent","--text-1"].map(k=>getComputedStyle(document.body).getPropertyValue(k).trim()));
 const workLight=await colors();
 await page.locator('#zone-switch [data-zone="gov"]').click();
 await expect(page.locator("#gov-home-title")).toHaveText("今天要治理什么？");
 expect(await colors()).not.toEqual(workLight);
 await expect(page.locator(".gov-lifecycle")).not.toHaveAttribute("open","");
 await page.locator(".gov-lifecycle summary").click();
 await expect(page.locator(".gov-lifecycle p")).toBeVisible();
 await page.locator(".gov-lifecycle summary").click();
 await expect(page.locator(".gov-lifecycle p")).toBeHidden();
 await expect(page.locator("#composer-ta")).toBeVisible();
 if(evidence)await page.screenshot({path:join(evidence,"design-light.png"),animations:"disabled"});
 await page.locator("#theme-toggle").click();
 await expect(page.locator("html")).toHaveAttribute("data-theme","dark");
 // 深色底取自深色主题令牌 --canvas（GOV-UI-07 起为 Kimi 基线 #121212），不写死旧值；
 // 关键是治理区确实吃深色主题，且与浅色基面不同。
 const darkCanvas = await page.evaluate(()=>getComputedStyle(document.documentElement).getPropertyValue("--canvas").trim());
 expect((await colors())[0]).toBe(darkCanvas);
 expect((await colors())[0]).not.toBe(workLight[0]);
 if(evidence)await page.screenshot({path:join(evidence,"design-dark.png"),animations:"disabled"});
 await page.locator('#gov-surface-nav [data-gov-mode="team"]').click();
 await expect(page.locator("#gov-team-roster .gov-bot-card")).toHaveCount(3);
 if(evidence)await page.screenshot({path:join(evidence,"team-dark.png"),animations:"disabled"});
 await openAuditView(page);
 await expect(page.locator("#gov-summary .gov-target-head")).toBeVisible();
 if(evidence)await page.screenshot({path:join(evidence,"audit-dark.png"),animations:"disabled"});
 await page.locator('#zone-switch [data-zone="work"]').click();
 // 主题是全局的：切到 Work 后仍应是同一套深色，不再残留治理区专属底色。
 expect((await colors())[0]).toBe(darkCanvas);
 await page.locator("#theme-toggle").click();
 expect(await colors()).toEqual(workLight);
 await page.locator('#zone-switch [data-zone="gov"]').click();
 await page.setViewportSize({width:375,height:812});
 await expect.poll(()=>page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1)).toBe(true);
 if(evidence)await page.screenshot({path:join(evidence,"design-mobile.png"),animations:"disabled",fullPage:true});
 expect(errors).toEqual([]);
});
