/* 审计台已移出治理侧栏：缺陷调查改成治理对话右侧的分栏，
   独立审计视图（data-view="audit"）仍由深链 #/audit 进入。
   e2e 里原先点侧栏入口的地方统一走这个 helper。

   目标列表在上一轮已改成顶栏「切换目标」浮层（默认收起），需要点开才可见；
   只有要操作目标列表的 spec 才传 { targets: true } 展开它。 */
export async function openAuditView(page, { targets = false } = {}) {
  await page.evaluate(() => { location.hash = "#/audit"; });
  await page.waitForFunction(() => document.getElementById("main")?.dataset.view === "audit");
  if (!targets) return;
  const pop = page.locator("#gov-audit-targets");
  if (await pop.isVisible()) return;
  const toggle = page.locator("[data-gov-targets-toggle]");
  if (await toggle.count()) {
    await toggle.click();
    // 打不开就在这里失败：吞掉的话，原因会被推给后面一条不相干的断言。
    await pop.waitFor({ state: "visible", timeout: 10_000 });
  }
}

/* 「新建审计」的目标输入框收在顶栏折叠区里（默认收起）。
   展开后返回输入框；入口打不开同样在这里失败。 */
export async function openNewAuditForm(page) {
  const box = page.locator(".gov-new-audit-box");
  const summary = box.locator(":scope > summary");
  await summary.waitFor({ state: "visible", timeout: 10_000 });
  if (!(await box.evaluate(el => el.open))) await summary.click();
  const input = page.locator("#gov-target-input");
  await input.waitFor({ state: "visible", timeout: 10_000 });
  return input;
}

/* 团队面的四个区段收进分段控件：一次只展开一个，其余留在 DOM 里但隐藏。
   要操作某个区段（派活 / 目标蜂群 / 定时排程 / 常驻角色）先选中它。 */
export async function openTeamTab(page, name) {
  const tab = page.locator(`.gov-team [data-gov-team-tab="${name}"]`);
  await tab.waitFor({ state: "visible", timeout: 10_000 });
  if ((await tab.getAttribute("aria-selected")) !== "true") await tab.click();
  const panel = page.locator(`.gov-team [data-gov-team-panel="${name}"]`);
  await panel.waitFor({ state: "visible", timeout: 10_000 });
  return panel;
}
