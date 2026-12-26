import { test, expect } from "@playwright/test";

/* ZCODE-COMPOSER-01：ZCode 式 Composer（结构 + 运行逻辑）× Kimi 视觉。
   全部离线 mock（page.route），不触发任何真实模型调用：
   1) Work 运行中：停止键 ↔ 排队/插话键、状态胶囊、dock 队列、上下文容量弹层
   2) Chat 流式中：发送键切「加入队列」，队列托盘显示并在回复结束后自动续发
   3) Chat 流式中手动停止：队列暂停保留，点「继续发送队列」后恢复发送
   4) 草稿按 scope 保存、切换恢复与刷新恢复
   5) ↑ 历史导航：空输入恢复上一条；输入框非空不劫持光标
   6) 对话态 ≥15 KiB 长文本粘贴转 .txt 附件
   7) 「+」菜单底部快捷键图例与 ↑↓ 焦点循环
   8) 移动端 390px：紧凑工具栏单行、无横向溢出 */

const RUN_ID = "zk-run-1";

function workSnapshot() {
  const started = new Date(Date.now() - 4000).toISOString();
  const ev = (sequence, type, at, detail = {}) => ({
    sequence, type, at, payload: { detail }, prev_hash: null, hash: `hash-${sequence}`,
  });
  return {
    task: {
      id: `task-${RUN_ID}`,
      objective: "ZCode Composer 运行态验证",
      binding: { scenario: "general-research", spec: { mode: "open" } },
    },
    rounds: [{
      index: 1,
      proposal: { steps: [{ id: "test", tool: "run_command", arguments: { command: "npm", args: ["test"] } }] },
      decision: { allowed: true, code: "PASS", tool: "run_command" },
      observation: null,
      plan: {
        revision: 1,
        todos: [
          { id: "read", text: "读取项目配置", tool: "read_file", status: "done" },
          { id: "test", text: "运行回归测试", tool: "run_command", status: "active" },
        ],
      },
      plan_after: null,
      budget_after: { tokens_used: 4096, limits: { max_tokens: 8192 } },
    }],
    events: [
      ev(1, "task_created", started),
      ev(2, "model_started", started, { round: 1 }),
      ev(3, "tool_started", started, { round: 1, tool: "run_command", arguments: { command: "npm", args: ["test"] } }),
    ],
    terminal: null,
  };
}

async function openRunningWork(page) {
  const snapshot = workSnapshot();
  await page.route("**/api/runs", route => {
    if (route.request().method() !== "GET") return route.continue();
    return route.fulfill({ contentType: "application/json", body: JSON.stringify([
      { id: RUN_ID, objective: snapshot.task.objective, template: "general-research", status: "running" },
    ]) });
  });
  await page.route(`**/api/runs/${RUN_ID}/stream`, route => route.fulfill({
    status: 200,
    headers: { "Content-Type": "text/event-stream", "Cache-Control": "no-cache" },
    body: `retry: 60000\n\nevent: snapshot\ndata: ${JSON.stringify({ snapshot, pending: null, finished: false })}\n\n`,
  }));
  await page.goto(`/?run=${RUN_ID}`);
  await expect(page.locator("body")).toHaveAttribute("data-booted", "1");
}

function sse(frames) {
  return frames.map(([type, data]) => `data: ${JSON.stringify({ type, ...data })}\n\n`).join("");
}

test("Work 运行中：停止键 ↔ 排队/插话键、状态胶囊、dock 队列与上下文弹层", async ({ page }) => {
  const posted = [];
  const steered = [];
  let seq = 0;
  await openRunningWork(page);
  await page.route(`**/api/runs/${RUN_ID}/messages`, route => {
    posted.push(route.request().postDataJSON());
    seq += 1;
    return route.fulfill({ contentType: "application/json", body: JSON.stringify({ messageId: `zk-msg-${seq}` }) });
  });
  await page.route(`**/api/runs/${RUN_ID}/steer`, route => {
    steered.push(route.request().postDataJSON());
    return route.fulfill({ contentType: "application/json", body: JSON.stringify({ ok: true }) });
  });

  const send = page.locator("#send");
  const ta = page.locator("#composer-ta");
  const statusRow = page.locator("#zk-status-row");
  const dock = page.locator("#zk-composer-dock");

  // 运行中空输入 → ZCode 停止方块键
  await expect(send).toHaveClass(/stop/);
  await expect(send).toHaveAttribute("aria-label", "停止运行");

  // 状态胶囊行：Enter 投递切换 + 真实计划进度
  await expect(statusRow).toBeVisible();
  await expect(statusRow.locator('[data-zk-status-act="toggle-followup"]')).toContainText("Enter：排队");
  await expect(statusRow).toContainText("计划");
  await expect(statusRow).toContainText("1/2");

  // 输入文字 → 立即切回发送圆钮（run-followup：加入队列）
  await ta.fill("先补一个回归用例");
  await expect(send).not.toHaveClass(/stop/);
  await expect(send).toHaveAttribute("data-zk-primary-action", "run-followup");
  await expect(send).toHaveAttribute("title", /加入队列/);
  await send.click();

  await expect.poll(() => posted.length).toBe(1);
  expect(posted[0]).toMatchObject({ text: "先补一个回归用例" });
  const firstItem = dock.locator("#queued-slot .q-item").first();
  await expect(firstItem.locator(".q-text")).toHaveText("先补一个回归用例");
  await expect(firstItem.locator(".q-state")).toContainText("排队中");
  await expect(ta).toHaveValue("");

  // 切换「插话优先」→ 点击发送走真实 /steer，队内置顶并标记 ⚡
  await statusRow.locator('[data-zk-status-act="toggle-followup"]').click();
  await expect(statusRow.locator('[data-zk-status-act="toggle-followup"]')).toContainText("Enter：插话优先");
  await ta.fill("这个先做");
  await expect(send).toHaveAttribute("title", /优先插话/);
  await send.click();
  await expect.poll(() => steered.length).toBe(1);
  expect(steered[0]).toMatchObject({ messageId: "zk-msg-2" });
  await expect(page.locator("#toast")).toContainText("已插话");
  await expect(dock.locator("#queued-slot .q-item").first().locator(".q-text")).toHaveText("这个先做");
  await expect(dock.locator("#queued-slot .q-item").first()).toHaveClass(/steered/);

  // 上下文容量环：真实预算 4096/8192 → 弹层 50%，Esc 关闭
  const ring = page.locator("#ctx-ring");
  await expect(ring).toBeVisible();
  await ring.click();
  const pop = page.locator("#zk-ctx-popover");
  await expect(pop).toBeVisible();
  await expect(pop).toContainText("上下文容量");
  await expect(pop).toContainText("50%");
  await expect(pop).toContainText("4,096");
  await page.keyboard.press("Escape");
  await expect(pop).toBeHidden();
});

test("Chat 流式中：发送键切「加入队列」，回复结束后队列自动续发", async ({ page }) => {
  let call = 0;
  const bodies = [];
  let releaseFirst;
  const firstGate = new Promise(resolve => { releaseFirst = resolve; });

  await page.route("**/api/chat/send", async route => {
    call += 1;
    bodies.push(route.request().postDataJSON());
    if (call === 1) {
      await firstGate;
      return route.fulfill({
        status: 200,
        headers: { "Content-Type": "text/event-stream" },
        body: sse([
          ["start", { thread_id: "zk-chat-1", thread_title: "排队测试", assistant_id: "zk-a1", can_stop: true }],
          ["delta", { text: "第一答" }],
          ["done", { message: { id: "zk-a1", text: "第一答", usage: {} } }],
        ]),
      });
    }
    return route.fulfill({
      status: 200,
      headers: { "Content-Type": "text/event-stream" },
      body: sse([
        ["start", { thread_id: "zk-chat-1", thread_title: "排队测试", assistant_id: "zk-a2", can_stop: true }],
        ["delta", { text: "第二答" }],
        ["done", { message: { id: "zk-a2", text: "第二答", usage: {} } }],
      ]),
    });
  });

  await page.goto("/");
  await expect(page.locator("body")).toHaveAttribute("data-booted", "1");
  await page.getByRole("button", { name: "新对话" }).first().click();
  const ta = page.locator("#composer-ta");
  await expect(ta).toHaveAttribute("placeholder", "给 FCode 发消息…");
  const send = page.locator("#send");

  await ta.fill("第一问");
  await send.click();
  await expect.poll(() => call).toBe(1);
  expect(bodies[0].text).toBe("第一问");

  // 流式态空输入 → 停止键；状态胶囊显示「正在生成回复」
  await expect(send).toHaveClass(/stop/);
  const stopPill = page.locator('[data-zk-status-act="stop-chat"]');
  await expect(stopPill).toBeVisible();
  await expect(stopPill).toContainText("正在生成回复");

  // 同时按 ZCode Mr 规则：一输入文字立刻切回「加入队列」发送键
  await ta.fill("排队的问题");
  await expect(send).not.toHaveClass(/stop/);
  await expect(send).toHaveAttribute("data-zk-primary-action", "chat-followup");
  await expect(send).toHaveAttribute("aria-label", "排队发送（当前回复结束后自动发出）");
  await send.click();

  const tray = page.locator("#zk-chat-queue");
  await expect(tray).toBeVisible();
  await expect(tray.locator(".q-head-title")).toContainText("待发送消息 · 1 条");
  await expect(tray.locator(".q-item .q-text")).toHaveText("排队的问题");
  await expect(ta).toHaveValue("");

  // 放开第一轮流：回复结束后队列自动续发第二条
  releaseFirst();
  await expect(page.locator(".chat-msg.assistant").last()).toContainText("第一答");
  await expect.poll(() => call, { timeout: 15_000 }).toBe(2);
  expect(bodies[1].text).toBe("排队的问题");
  await expect(page.locator(".chat-msg.assistant").last()).toContainText("第二答");
  await expect(tray).toBeHidden();
});

test("Chat 流式中手动停止：队列暂停保留，点「继续发送队列」恢复发送", async ({ page }) => {
  let call = 0;
  let releaseFirst;
  let releaseSecond;
  const firstGate = new Promise(resolve => { releaseFirst = resolve; });
  const secondGate = new Promise(resolve => { releaseSecond = resolve; });

  await page.route("**/api/chat/send", async route => {
    call += 1;
    if (call === 1) {
      await firstGate;
      try {
        await route.fulfill({
          status: 200,
          headers: { "Content-Type": "text/event-stream" },
          body: sse([
            ["start", { thread_id: "zk-chat-2", thread_title: "暂停测试", assistant_id: "zk-b1", can_stop: false }],
            ["delta", { text: "被中断的回答" }],
          ]),
        });
      } catch { /* 页面已 abort 本次 fetch */ }
      return;
    }
    await secondGate;
    return route.fulfill({
      status: 200,
      headers: { "Content-Type": "text/event-stream" },
      body: sse([
        ["start", { thread_id: "zk-chat-2", thread_title: "暂停测试", assistant_id: "zk-b2", can_stop: true }],
        ["delta", { text: "恢复后的回答" }],
        ["done", { message: { id: "zk-b2", text: "恢复后的回答", usage: {} } }],
      ]),
    });
  });

  await page.goto("/");
  await expect(page.locator("body")).toHaveAttribute("data-booted", "1");
  await page.getByRole("button", { name: "新对话" }).first().click();
  const ta = page.locator("#composer-ta");
  const send = page.locator("#send");

  await ta.fill("会被中断的一问");
  await send.click();
  await expect.poll(() => call).toBe(1);
  // 流式（canStop=false 的 legacy 流）：空输入 → 停止键；入队一条后按停止
  await expect(send).toHaveClass(/stop/);
  await ta.fill("中断后仍要发的消息");
  await send.click();
  const tray = page.locator("#zk-chat-queue");
  await expect(tray.locator(".q-item .q-text")).toHaveText("中断后仍要发的消息");

  await expect(send).toHaveClass(/stop/);
  await send.click();
  await expect(tray.locator(".zk-q-banner")).toContainText("队列已暂停");
  await expect(tray.locator(".zk-q-banner")).toContainText("继续发送队列");
  await expect(tray.locator(".q-item .q-state")).toContainText("已暂停");

  // 点「继续发送队列」→ 重新发出排队消息
  await tray.locator('[data-zk-q="resume"]').click();
  await expect.poll(() => call, { timeout: 15_000 }).toBe(2);
  releaseSecond();
  releaseFirst();
  await expect(page.locator(".chat-msg.assistant").last()).toContainText("恢复后的回答");
  await expect(tray).toBeHidden();
});

test("草稿按 scope 保存：Work 首页与 Chat 草稿互不覆盖，刷新后恢复", async ({ page }) => {
  await page.route("**/api/chat/send", route => route.fulfill({
    status: 200,
    headers: { "Content-Type": "text/event-stream" },
    body: sse([
      ["start", { thread_id: "zk-draft-thread", thread_title: "草稿", assistant_id: "zk-d1" }],
      ["done", { message: { id: "zk-d1", text: "收到", usage: {} } }],
    ]),
  }));
  await page.goto("/");
  await expect(page.locator("body")).toHaveAttribute("data-booted", "1");
  const ta = page.locator("#composer-ta");
  await expect(ta).toHaveAttribute("placeholder", "描述你想完成的任务…");

  await ta.fill("待办草稿：先把回归跑通");
  await expect.poll(() => page.evaluate(() => {
    const raw = localStorage.getItem("fa.zkDrafts.v1") || "";
    return raw.includes("待办草稿") && raw.includes("work:home");
  })).toBe(true);

  await page.getByRole("button", { name: "新对话" }).first().click();
  await expect(ta).toHaveAttribute("placeholder", "给 FCode 发消息…");
  await expect(ta).toHaveValue("");
  await ta.fill("对话草稿：整理测试结论");
  await expect.poll(() => page.evaluate(() => (localStorage.getItem("fa.zkDrafts.v1") || "").includes("对话草稿"))).toBe(true);

  // 刷新回到 Work 首页：恢复首页草稿；再进新对话：恢复对话草稿
  await page.reload();
  await expect(page.locator("body")).toHaveAttribute("data-booted", "1");
  await expect(ta).toHaveValue("待办草稿：先把回归跑通");
  await page.getByRole("button", { name: "新对话" }).first().click();
  await expect(ta).toHaveValue("对话草稿：整理测试结论");
});

test("↑ 历史导航：空输入恢复上一条，输入框非空不劫持光标", async ({ page }) => {
  await page.route("**/api/chat/send", route => route.fulfill({
    status: 200,
    headers: { "Content-Type": "text/event-stream" },
    body: sse([
      ["start", { thread_id: "zk-hist-thread", thread_title: "历史", assistant_id: "zk-h1" }],
      ["delta", { text: "历史收到" }],
      ["done", { message: { id: "zk-h1", text: "历史收到", usage: {} } }],
    ]),
  }));
  await page.goto("/");
  await expect(page.locator("body")).toHaveAttribute("data-booted", "1");
  await page.getByRole("button", { name: "新对话" }).first().click();
  const ta = page.locator("#composer-ta");

  await ta.fill("历史第一问");
  await ta.press("Enter");
  await expect(page.locator(".chat-msg.assistant").last()).toContainText("历史收到");
  await expect(ta).toHaveValue("");

  await ta.press("ArrowUp");
  await expect(ta).toHaveValue("历史第一问");
  await ta.press("ArrowDown");
  await expect(ta).toHaveValue("");

  await ta.fill("正在写的文字");
  await ta.press("ArrowUp");
  await expect(ta).toHaveValue("正在写的文字");
});

test("对话态长文本粘贴（≥15 KiB）转为 .txt 附件而非塞进输入框", async ({ page }) => {
  await page.goto("/");
  await expect(page.locator("body")).toHaveAttribute("data-booted", "1");
  await page.getByRole("button", { name: "新对话" }).first().click();
  const ta = page.locator("#composer-ta");
  await expect(ta).toHaveAttribute("placeholder", "给 FCode 发消息…");
  const send = page.locator("#send");
  await expect(send).toBeDisabled();

  await page.evaluate(() => {
    const dt = new DataTransfer();
    dt.setData("text/plain", "x".repeat(16 * 1024));
    const target = document.getElementById("composer-ta");
    target.dispatchEvent(new ClipboardEvent("paste", { clipboardData: dt, bubbles: true, cancelable: true }));
  });

  const chip = page.locator("#chat-attach-chips .chat-file").first();
  await expect(chip).toBeVisible();
  await expect(chip).toContainText(/pasted-text-\d{4}-\d{1,2}-\d{1,2}-\d{2}-\d{2}-\d{2}\.txt/);
  await expect(ta).toHaveValue("");
  await expect(send).toBeEnabled();

  // 移除附件后回到无可发送状态
  await page.locator("#chat-attach-chips .chat-file-x").first().click();
  await expect(page.locator("#chat-attach-chips")).toBeHidden();
  await expect(send).toBeDisabled();
});

test("「+」菜单底部快捷键图例与 ↑↓ 焦点循环", async ({ page }) => {
  await page.goto("/");
  await expect(page.locator("body")).toHaveAttribute("data-booted", "1");
  const plus = page.locator("#composer-open");
  await expect(plus).toBeEnabled();
  await plus.click();
  const menu = page.locator("#composer-add-menu");
  await expect(menu).toBeVisible();
  const foot = menu.locator(".zk-add-menu-foot");
  await expect(foot).toBeVisible();
  await expect(foot).toContainText("添加上下文");
  await expect(foot).toContainText("选择能力");
  await expect(foot.locator(".zk-code").first()).toHaveText("@");

  await page.keyboard.press("ArrowDown");
  await expect.poll(() => page.evaluate(() => {
    const menu = document.getElementById("composer-add-menu");
    return !!(menu && document.activeElement && menu.contains(document.activeElement));
  })).toBe(true);
  const firstFocused = await page.evaluate(() => document.activeElement && document.activeElement.textContent);
  await page.keyboard.press("ArrowDown");
  const secondFocused = await page.evaluate(() => document.activeElement && document.activeElement.textContent);
  expect(secondFocused).not.toBe(firstFocused);
  await page.keyboard.press("ArrowUp");
  const backFocused = await page.evaluate(() => document.activeElement && document.activeElement.textContent);
  expect(backFocused).toBe(firstFocused);

  // Toggling a mode replaces the buttons. Focus must follow the same action.
  const fast = menu.locator("#fast-btn");
  await expect(fast).toBeFocused();
  const pressed = await fast.getAttribute("aria-pressed");
  await page.keyboard.press("Enter");
  await expect(fast).toHaveAttribute("aria-pressed", String(pressed !== "true"));
  await expect(fast).toBeFocused();
  await page.keyboard.press("Enter");
  await expect(fast).toHaveAttribute("aria-pressed", pressed);
  await expect(fast).toBeFocused();

  await page.keyboard.press("Escape");
  await expect(menu).toBeHidden();
  await expect(plus).toBeFocused();
});

test("移动端 390px：Composer 紧凑工具栏单行、无横向溢出", async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 674 });
  await page.goto("/");
  await expect(page.locator("body")).toHaveAttribute("data-booted", "1");
  await page.getByRole("button", { name: "打开导航" }).click();
  await page.getByRole("button", { name: /新对话/ }).first().click();
  const ta = page.locator("#composer-ta");
  await ta.fill("移动端输入");
  await expect.poll(() => page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1)).toBe(true);

  const geom = await page.evaluate(() => {
    const box = document.getElementById("composer-box").getBoundingClientRect();
    const bar = document.querySelector("#composer-box .composer-bar").getBoundingClientRect();
    const send = document.getElementById("send").getBoundingClientRect();
    const label = document.getElementById("approval-label");
    return {
      compact: document.querySelector(".composer").classList.contains("zk-compact"),
      boxRight: box.right,
      sendRight: send.right,
      barHeight: bar.height,
      labelDisplay: label ? getComputedStyle(label).display : null,
    };
  });
  expect(geom.compact).toBe(true);
  expect(geom.sendRight).toBeLessThanOrEqual(geom.boxRight + 1);
  expect(geom.barHeight).toBeLessThan(60);
  expect(geom.labelDisplay).toBe("none");
});