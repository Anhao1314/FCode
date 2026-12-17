import { test, expect } from "@playwright/test";

/* R1: 从对话命令卡进入页面。必须等 boot 完成标记——boot 的 newChat()
   会把视图打回首页并清空输入框，早于 boot 输入的斜杠命令会被吞掉。 */
async function slashCommand(page, cmd) {
  await page.waitForSelector('body[data-booted="1"]', { state: "attached" });
  await page.locator("#composer-ta").fill(cmd);
  await page.keyboard.press("Enter");
}

/* R1 家族预算守恒后，父运行必须留出自己的编排余量：两个子代理的默认
   100k token 授权不能吃掉父预算的最后一滴。这是操作员在派生前显式划定
   的上限，不是测试替身。 */
const PARENT_BUDGET = {
  maxCalls: 12, maxReads: 30, maxCostMicrousd: 500_000, maxTokens: 260_000,
};


/* 子代理编排 E2E：确定性脚本缝（FCODE_MOCK_SUBAGENTS）驱动完整链路——
   父运行提议 spawn → 审批卡批准 → 两个只读子代理并行创建 → join →
   摘要回父 → 父写产物终态；账本亮父子徽章。 */

test("spawn 审批 → 子代理并行 → 摘要回父 → 账本徽章", async ({ page }) => {
  test.setTimeout(180_000);
  const marker = `E2E 编排 ${Date.now()}`;
  // 父运行经 API 预置:spec 键 mock_spawn_subagents 是规划器的确定性
  // 编排缝(离线 mock 跟计划走);审批 consequential → spawn 过审批卡
  const created = await page.request.post("/api/runs", {
    data: {
      objective: `${marker}：分两个子问题并行调查`,
      template: "general-research", approval: "consequential",
      spec: {
        mode: "open",
        budget: PARENT_BUDGET,
        mock_spawn_subagents: ["子问题A：列出工作区文件并总结", "子问题B：读取任一 md 文件并概括"],
      },
    },
  });
  expect(created.ok()).toBeTruthy();
  const parent = await created.json();

  await page.goto("/");
  // 从账本打开父运行(顺带覆盖 openLive 回放路径)
  // R1: 账本从对话命令卡进入
  await slashCommand(page, "/账本");
  const parentRow = page.locator("[data-led-row]", { hasText: marker });
  await expect(parentRow).toBeVisible({ timeout: 15_000 });
  await parentRow.click();
  const thread = page.locator("#thread");
  await expect(thread).toBeVisible({ timeout: 20_000 });

  // spawn_subagents 的审批卡出现(写 effect → consequential 过审批)
  const decision = thread.locator('[data-thread-item="approval"] [data-decision="allow"]');
  await expect(decision).toBeVisible({ timeout: 30_000 });
  await decision.click();

  // join 后:spawn 工具卡完成,摘要回传(子运行 id 出现在结果里)
  const spawnCard = thread.locator('[data-thread-item="tool"]', { hasText: "spawn_subagents" }).first();
  await expect(spawnCard).toContainText("完成", { timeout: 120_000 });
  await expect(spawnCard).toContainText("run-", { timeout: 5_000 });

  // 子运行真实存在且为内部子代理模板
  const list = await (await page.request.get("/api/runs")).json();
  const children = list.filter(r => (r.spec || {}).parent_run_id === parent.id);
  expect(children.length, "两个子代理运行已创建").toBe(2);
  for (const child of children) {
    expect(child.template).toBe("general-subagent");
  }

  // 子运行必须**真的执行过**：对象创建成功不等于跑过。
  // 父运行此刻还没有 workspace/（惰性创建），所以子运行拿到的是空副本——
  // 这不是失败，但子运行必须有自己的终态，且装配阶段不能崩。
  // （列表接口不带 error 字段，装配异常的判定看 trace 的 terminal。）
  for (const child of children) {
    await expect(async () => {
      const runs = await (await page.request.get("/api/runs")).json();
      const me = runs.find(r => r.id === child.id);
      expect(["succeeded", "failed", "denied", "stopped"]).toContain(me?.status);
    }).toPass({ timeout: 120_000, intervals: [3_000] });
    const trace = await (await page.request.get(`/api/runs/${child.id}/trace`)).json();
    const terminal = trace.terminal || {};
    expect(terminal.status, `子运行 ${child.id} 没有终态`).toBeTruthy();
    expect(
      String((terminal.failure || {}).message || ""),
      "子运行在装配阶段崩溃（workspace 拷贝失败）",
    ).not.toContain("FileNotFoundError");
  }

  // spawn 工具卡的结果里必须有子运行的真实终态，而不是只有 id。
  const spawnText = await spawnCard.innerText();
  expect(spawnText).toMatch(/succeeded|failed|denied|stopped/);

  // 汇总写入 research.md 是另一个写动作，同样要操作员逐次批准。spawn 的
  // 批准不覆盖下一道门；用例必须像真实操作员一样把每道门看清楚。
  const finalWrite = thread.locator('[data-thread-item="approval"] [data-decision="allow"]');
  await expect(finalWrite).toBeVisible({ timeout: 60_000 });
  await finalWrite.click();

  // 父运行终态(子代理只读调查后,汇总写入 research.md)
  await expect(async () => {
    const runs = await (await page.request.get("/api/runs")).json();
    const me = runs.find(r => r.id === parent.id);
    expect(me?.status).toBe("succeeded");
  }).toPass({ timeout: 120_000, intervals: [3_000] });

  // 账本父行亮扇出徽章
  // R1: 账本从对话命令卡进入
  await slashCommand(page, "/账本");
  await expect(page.locator("#main")).toHaveAttribute("data-view", "ledger");
  await expect(parentRow.locator(".led-lineage")).toHaveText(/子代理 ×\d/);
});

test("子代理行在账本亮子代理徽章", async ({ page }) => {
  // R1 以后，带 parent_run_id 的运行必须有父账本里可核对的 family grant；
  // 手工伪造这样一条 run 会被正确拒绝，所以徽章用例走真实派生链路。
  const stamp = Date.now();
  const marker = `E2E 子行父 ${stamp}`;
  const childObjective = `E2E 子徽章 ${stamp}`;
  const created = await page.request.post("/api/runs", {
    data: {
      objective: marker, template: "general-research", approval: "consequential",
      spec: {
        mode: "open", budget: PARENT_BUDGET,
        mock_spawn_subagents: [childObjective],
      },
    },
  });
  expect(created.ok()).toBeTruthy();
  const parent = await created.json();
  await page.goto("/");
  // R1: 账本从对话命令卡进入
  await slashCommand(page, "/账本");
  const parentRow = page.locator("[data-led-row]", { hasText: marker });
  await expect(parentRow).toBeVisible({ timeout: 15_000 });
  await parentRow.click();
  const decision = page.locator('#thread [data-thread-item="approval"] [data-decision="allow"]');
  await expect(decision).toBeVisible({ timeout: 30_000 });
  await decision.click();

  let child;
  await expect(async () => {
    const list = await (await page.request.get("/api/runs")).json();
    child = list.find(r => (r.spec || {}).parent_run_id === parent.id
      && r.objective === childObjective);
    expect(child, "真实派生的子运行已登记").toBeTruthy();
  }).toPass({ timeout: 60_000, intervals: [1_000] });

  await page.reload();
  await slashCommand(page, "/账本");
  const row = page.locator("[data-led-row]", { hasText: childObjective });
  await expect(row).toBeVisible({ timeout: 15_000 });
  await expect(row.locator(".led-lineage").first()).toHaveText("子代理");
  await expect(row.locator(".led-lineage").nth(1)).toHaveText("子代理来源");
});
