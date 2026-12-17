import { test, expect } from "@playwright/test";

/* 流式活动行的可见性（core/chat-live.js + chat.css 的 .chat-activity）。
   单测只保证标记里有五个点；这条保证点真的画得出来——点阵外层一旦不是 flex，
   点就退化成行内元素、宽高归零，指示器整行只剩一行与正文同大的字。 */

async function measure(page) {
  return page.evaluate(async () => {
    const { chatMessageHtml } = await import("/core/chat-view.js");
    const host = document.createElement("div");
    host.className = "chat-thread";
    host.style.cssText = "position:static;height:auto";
    host.innerHTML = [
      chatMessageHtml({ id: "live-connecting", role: "assistant", text: "", status: "streaming" }),
      chatMessageHtml({ id: "live-output", role: "assistant", text: "正在输出的回答。", status: "streaming",
        blocks: [{ type: "text", text: "正在输出的回答。" }] }),
    ].join("");
    const main = document.querySelector("#main");
    main.append(host);
    const connecting = host.querySelector('[data-msg-id="live-connecting"]');
    const output = host.querySelector('[data-msg-id="live-output"]');
    const size = el => { const r = el.getBoundingClientRect(); return { w: r.width, h: r.height }; };
    const px = el => parseFloat(getComputedStyle(el).fontSize);
    const out = {
      dots: [...connecting.querySelectorAll(".chat-typing i")].map(size),
      labelPx: px(connecting.querySelector(".chat-activity-label")),
      bodyPx: px(output.querySelector(".chat-md")),
      connectingLabel: connecting.querySelector(".chat-activity-label").textContent,
      outputLabel: output.querySelector(".chat-activity-label").textContent,
      pulse: size(output.querySelector(".chat-output-pulse")),
      animations: [...host.querySelectorAll(".chat-typing i, .chat-output-pulse")]
        .map(el => getComputedStyle(el).animationName),
    };
    host.remove();
    return out;
  });
}

test("流式活动行看得见：打字点有尺寸，标签是碎行，减少动效时停止动画", async ({ page }) => {
  await page.goto("/");
  await page.waitForSelector('body[data-booted="1"]');
  const normal = await measure(page);
  expect(normal.connectingLabel).toBe("正在连接");
  expect(normal.dots).toHaveLength(5);
  for (const dot of normal.dots) {
    expect(dot.w).toBeGreaterThanOrEqual(5);
    expect(dot.h).toBeGreaterThanOrEqual(5);
  }
  // 标签与 .chat-meta 同档：碎行小字，不与正文同大。
  expect(normal.labelPx).toBeLessThanOrEqual(13);
  expect(normal.labelPx).toBeLessThan(normal.bodyPx);

  expect(normal.outputLabel).toBe("正在输出");
  expect(normal.pulse.w).toBeGreaterThanOrEqual(6);
  expect(normal.pulse.h).toBeGreaterThanOrEqual(6);
  expect(normal.animations.every(name => name !== "none")).toBe(true);

  await page.emulateMedia({ reducedMotion: "reduce" });
  const reduced = await measure(page);
  expect(reduced.dots).toHaveLength(5);
  expect(reduced.animations.length).toBe(6);
  expect(reduced.animations.every(name => name === "none")).toBe(true);
});

test("对话代码可复制，完成运行默认收起过程，窄屏保持单列", async ({ page }) => {
  await page.goto("/");
  await page.waitForSelector('body[data-booted="1"]');
  await page.evaluate(async () => {
    const { chatMessageHtml } = await import("/core/chat-view.js");
    const { mirrorFrom, runMirrorHtml } = await import("/core/run-card.js");
    const app = document.getElementById("app");
    app.classList.add("chat-mode");
    const main = document.getElementById("main");
    main.dataset.view = "chat";
    const mirror = mirrorFrom({
      rounds: [{ index: 1, observation: { tool: "terminal", result: { exit_code: 0 } } }],
      terminal: { status: "succeeded", result: { verified: true, results: [] } },
    }, { status: "succeeded", finished: true });
    main.innerHTML = `<div class="chat-thread">${chatMessageHtml({
      id: "codex-ui-sample", role: "assistant", status: "ok",
      text: "回答正文\n\n```fcode_action\n{\"goal\":\"internal\"}\n```\n\n```js\nconst visible = true;\n```",
      blocks: [
        { type: "text", text: "回答正文\n```fcode_action\n{\"goal\":\"internal\"}\n```\n```js\nconst visible = true;\n```" },
      ],
    })}${runMirrorHtml({ id: "codex-run-sample" }, mirror, { run: { id: "run-sample" } })}</div>`;
  });

  await expect(page.locator(".chat-md")).toContainText("回答正文");
  await expect(page.locator(".chat-md")).not.toContainText("fcode_action");
  await expect(page.locator(".chat-code-bar")).toHaveCount(1);
  await expect(page.locator(".chat-code-bar")).toContainText("js");
  await page.locator("[data-chat-code-copy]").click();
  await expect(page.locator("#toast")).toContainText("代码已复制");

  const streamed = await page.evaluate(async () => {
    const { chatMessageHtml } = await import("/core/chat-view.js");
    const { patchChatLiveMessage } = await import("/core/chat-live.js");
    const host = document.createElement("div");
    host.innerHTML = chatMessageHtml({
      id: "codex-stream-sample", role: "assistant", status: "streaming",
      text: "正在回答\n```fcode",
      blocks: [{ type: "text", text: "正在回答\n```fcode" }],
    });
    const node = host.firstElementChild;
    const ok = patchChatLiveMessage(node, {
      id: "codex-stream-sample", role: "assistant", status: "streaming",
      text: "正在回答\n```fcode_action\n{\"goal\":\"internal\"}",
      blocks: [{ type: "text", text: "正在回答\n```fcode_action\n{\"goal\":\"internal\"}" }],
    });
    return { ok, text: node.textContent };
  });
  expect(streamed.ok).toBe(true);
  expect(streamed.text).toContain("正在回答");
  expect(streamed.text).not.toContain("fcode");

  const process = page.locator("[data-run-process]");
  await expect(process).not.toHaveAttribute("open", "");
  await expect(process.locator(".run-card-row")).toBeHidden();
  await process.locator("summary").click();
  await expect(process.locator(".run-card-row")).toBeVisible();

  await page.setViewportSize({ width: 390, height: 844 });
  await expect.poll(() => page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1)).toBe(true);
  await expect(page.locator(".chat-msg.assistant .ai-avatar")).toBeHidden();
  await expect(page.locator(".chat-code-copy")).toBeVisible();
});
