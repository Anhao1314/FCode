import { test, expect } from "@playwright/test";

test.describe("ZCode 结构骨架 × Kimi 视觉与交互", () => {
  test("侧栏任务列表工具条：筛选真实生效、视图模式切换并持久化、Esc 恢复", async ({ page }) => {
    await page.setViewportSize({ width: 1440, height: 900 });
    await page.goto("/");
    await page.waitForSelector('body[data-booted="1"]');
    await expect(page.locator(".zk-list-title")).toHaveText("任务列表");
    await expect(page.locator(".side-section-icon").first()).toBeVisible();

    // 先进入对话语境并造一条有辨识度的对话，让筛选可验证（首页默认发 Work 委托）
    await page.getByRole("button", { name: "新对话" }).first().click();
    await expect(page.locator("#composer-ta")).toHaveAttribute("placeholder", "给 FCode 发消息…");
    await page.locator("#composer-ta").fill("ZK-A7F3");
    await page.locator("#composer-ta").press("Enter");
    // 离线 mock 先发起 write_file 审批；允许并完成回合一，新对话才会出现在侧栏列表
    const approval = page.locator(".chat-tool-approval");
    await expect(approval).toBeVisible({ timeout: 20_000 });
    await approval.locator("[data-tool-allow]").click();
    await expect(page.locator(".chat-msg").last()).toContainText("离线 Mock 回复", { timeout: 20_000 });
    await expect(page.locator("#chat-nav .chat-row").filter({ hasText: "ZK-A7F3" }).first()).toBeVisible({ timeout: 20_000 });

    // 打开列表筛选，输入标记后只剩匹配行；清空 + Esc 关闭并恢复
    await page.locator("[data-zk-filter-toggle]").click();
    await expect(page.locator("[data-zk-filter-bar]")).toBeVisible();
    await page.locator("#zk-side-filter-input").fill("ZK-A7F3");
    await expect(page.locator("#chat-nav .chat-row:not([hidden])")).toHaveCount(1);
    await expect(page.locator("#chat-nav .chat-row:not([hidden])").first()).toContainText("ZK-A7F3");
    await expect(page.locator("[data-zk-filter-meta]")).toContainText("筛选结果");
    await page.keyboard.press("Escape"); // 第一次 Esc 清空筛选词
    await expect(page.locator("#zk-side-filter-input")).toHaveValue("");
    await page.keyboard.press("Escape"); // 第二次 Esc 收起筛选条
    await expect(page.locator("[data-zk-filter-bar]")).toBeHidden();

    // 视图菜单：切到紧凑列表并写入 localStorage，刷新后仍保留
    await page.locator("[data-zk-view-toggle]").click();
    await expect(page.locator("[data-zk-view-menu]")).toBeVisible();
    await page.locator('[data-zk-view-mode="compact"]').click();
    await expect(page.locator("body")).toHaveAttribute("data-zk-side-view", "compact");
    await expect(page.locator("[data-zk-view-menu]")).toBeHidden();
    expect(await page.evaluate(() => localStorage.getItem("fa.zkSideView"))).toBe("compact");
    await page.reload();
    await page.waitForSelector('body[data-booted="1"]');
    await expect(page.locator("body")).toHaveAttribute("data-zk-side-view", "compact");
  });

  test("Composer 项目胶囊菜单：新建→自动绑定→取消选择→搜索重选→手动设置闭环", async ({ page }) => {
    await page.setViewportSize({ width: 1440, height: 900 });
    await page.goto("/");
    await page.waitForSelector('body[data-booted="1"]');

    // 侧栏新建项目（会自动绑定到当前工作项目上下文）
    await page.locator("[data-proj-add]").first().click();
    const form = page.locator("[data-proj-form]");
    await expect(form).toBeVisible();
    await form.locator('input[name="name"]').fill("ZCode 胶囊项目");
    await form.locator('input[name="path"]').fill("/tmp");
    await form.locator(".proj-submit").click();
    await expect(page.locator("#project-composer .project-context-name")).toHaveText("ZCode 胶囊项目");
    await expect(page.locator("#composer-ta")).toHaveAttribute("placeholder", /ZCode 胶囊项目/);

    // 项目胶囊下拉：挂到 body，包含搜索与底部真实动作；选「不在项目中工作」解除绑定
    await page.locator("#project-composer [data-zk-project-toggle]").click();
    await expect(page.locator("body > #zk-project-menu")).toBeVisible();
    await expect(page.locator("[data-zk-proj-search]")).toBeFocused();
    await page.locator('[data-zk-proj-act="detach"]').click();
    await expect(page.locator("#zk-project-menu")).toBeHidden();
    await expect(page.locator("#composer-ta")).toHaveAttribute("placeholder", "描述你想完成的任务…");

    // 重新打开下拉，用搜索过滤后点选项目
    await page.locator("#project-composer [data-zk-project-toggle]").click();
    await expect(page.locator("#zk-project-menu")).toBeVisible();
    await page.locator("[data-zk-proj-search]").fill("不存在的项目xyz");
    await expect(page.locator(".zk-proj-empty")).toContainText("没有匹配的项目");
    await page.locator("[data-zk-proj-search]").fill("ZCode 胶囊");
    await expect(page.locator(".zk-proj-option")).toHaveCount(1);
    await page.locator(".zk-proj-option").first().click();
    await expect(page.locator("#zk-project-menu")).toBeHidden();
    await expect(page.locator("#project-composer .project-context-name")).toHaveText("ZCode 胶囊项目");
    await expect(page.locator("#composer-ta")).toHaveAttribute("placeholder", /ZCode 胶囊项目/);

    // Esc 关闭菜单
    await page.locator("#project-composer [data-zk-project-toggle]").click();
    await expect(page.locator("#zk-project-menu")).toBeVisible();
    await page.keyboard.press("Escape");
    await expect(page.locator("#zk-project-menu")).toBeHidden();

    // 右侧滑块按钮打开手动路径/验证命令表单（原契约保留）
    await page.locator("#project-composer [data-project-context-edit]").click();
    await expect(page.locator("#project-composer [role='dialog']")).toBeVisible();
    await expect(page.locator("[data-project-path]")).toBeVisible();
  });

  test("权限胶囊图标与色调随审批档位真实切换", async ({ page }) => {
    await page.setViewportSize({ width: 1440, height: 900 });
    await page.goto("/");
    await page.waitForSelector('body[data-booted="1"]');
    await expect(page.locator("#approval-btn")).toContainText("关键审批");
    await expect(page.locator("#approval-btn")).toHaveAttribute("data-apv-mode", "consequential");

    await page.locator("#approval-btn").click();
    await expect(page.locator("#approval-menu")).toBeVisible();
    await page.locator('[data-approval-mode="off"]').click();
    await expect(page.locator("#approval-label")).toHaveText("自动");
    await expect(page.locator("#approval-btn")).toHaveAttribute("data-apv-mode", "off");

    await page.locator("#approval-btn").click();
    await page.locator('[data-approval-mode="all"]').click();
    await expect(page.locator("#approval-btn")).toHaveAttribute("data-apv-mode", "all");
    await expect(page.locator("#approval-btn")).toContainText("逐步审批");
  });
});
