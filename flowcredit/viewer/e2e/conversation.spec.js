import { test, expect } from "@playwright/test";

test("对话按阶段绘制，手动折叠保留，审批、产物和执行详情可达", async ({page}) => {
  const errors = [];
  page.on("pageerror", error => errors.push(error.message));
  await page.goto("/");
  await page.waitForSelector('body[data-booted="1"]');
  await page.evaluate(async () => {
    const { chatMessageHtml } = await import("/core/chat-view.js");
    const { reconcileChat } = await import("/core/chat-reconcile.js");
    const { applyChatEvent } = await import("/core/chat-streams.js");
    const { patchChatLiveMessage } = await import("/core/chat-live.js");
    const main = document.getElementById("main");
    document.querySelector("#app").classList.add("chat-mode");
    main.dataset.view = "chat";
    main.innerHTML = '<div class="chat-thread"></div>';
    const host = main.firstElementChild;
    const assistant = {role:"assistant",id:"a1",text:"",status:"streaming"};
    const thread = {messages:[{id:"u1",role:"user",text:"阅读项目说明，整理一份开发指南。"},assistant]};
    window.emitFixture = event => {
      const update = applyChatEvent(thread,assistant,event);
      if (update.paint && patchChatLiveMessage(host.lastElementChild,assistant)) return;
      reconcileChat(host, thread.messages, {project:m=>m,card:()=>"",render:chatMessageHtml});
    };
    window.emitFixture({type:"start",thread_id:"sample",assistant_id:"a1"});
  });
  const send = event => page.evaluate(e=>window.emitFixture(e), event);
  await send({type:"wait",seconds:3});
  await send({type:"reasoning",text:"查看项目说明。"});
  await expect(page.locator(".chat-wait")).toHaveCount(0);
  const thought = page.locator(".chat-reasoning").first();
  await expect(thought).toHaveAttribute("open","");
  await thought.locator("summary").click();
  await send({type:"reasoning",text:"核对入口。"});
  await send({type:"tool_call",name:"read_file",call_id:"r",arguments:'{"path":"README.md"}',reasoning_end:12});
  await expect(thought).not.toHaveAttribute("open","");
  await send({type:"tool_result",call_id:"r",status:"ok",result:{bytes:1024}});
  await send({type:"reasoning",text:"整理运行步骤。"});
  await expect(page.locator(".chat-reasoning").last()).toHaveAttribute("open","");
  await page.locator(".fc-chain > summary").click();
  await send({type:"tool_call",name:"write_file",call_id:"w",arguments:'{"path":"docs/guide.md"}',reasoning_end:19});
  await send({type:"tool_approval",call_id:"w",approval_id:"p",preview:{path:"docs/guide.md"}});
  await expect(page.locator("[data-tool-allow]")).toBeVisible();
  await send({type:"tool_result",call_id:"w",status:"ok",result:{path:"docs/guide.md",bytes:2512}});
  await send({type:"delta",text:"已整理 **开发指南**。"});
  await send({type:"delta",text:"\n\n包含环境准备、启动命令和测试步骤。"});
  await expect(page.locator(".chat-md strong")).toHaveText("开发指南");
  await send({type:"done",message:{id:"a1",usage:{latency_ms:3820}}});
  await expect(page.locator(".fc-chain")).not.toHaveAttribute("open","");
  await expect(page.locator(".fc-clock")).toHaveCount(0);
  await expect(page.locator(".fc-file")).toContainText("尚未独立验收");
  await page.locator(".fc-chain > summary").click();
  await page.locator(".chat-tool-head").first().click();
  await expect(page.locator(".fc-tool-body").first()).toContainText("README.md");
  await page.locator(".chat-tool-head").first().click();
  await page.locator(".chat-reasoning summary").last().click();
  await expect(page.locator(".chat-reasoning-text").last()).toHaveText("整理运行步骤。");
  if(process.env.FCODE_DIALOG_SHOT) await page.locator(".chat-thread").screenshot({path:process.env.FCODE_DIALOG_SHOT});
  await page.setViewportSize({width:375,height:810});
  await expect.poll(()=>page.locator(".chat-thread").evaluate(el=>el.scrollWidth<=el.clientWidth+1)).toBe(true);
  await page.emulateMedia({ reducedMotion: "reduce" });
  await page.evaluate(() => { document.documentElement.dataset.theme="dark"; });
  await expect(page.locator(".fc-file")).toBeVisible();
  await expect.poll(()=>page.locator(".chat-thread").evaluate(el=>el.scrollWidth<=el.clientWidth+1)).toBe(true);
  if (process.env.FCODE_DIALOG_SHOT) await page.locator(".chat-thread").screenshot({path:process.env.FCODE_DIALOG_SHOT.replace(".png","-dark.png")});
  await page.locator("[data-path-copy]").click();
  await expect(page.locator("#toast")).toContainText("路径已复制");
  expect(errors).toEqual([]);
});

test("资料来源键盘添加与草稿同步，刷新不丢焦点", async ({page}) => {
  await page.goto("/");
  await page.waitForSelector('body[data-booted="1"]');
  await page.keyboard.press("ControlOrMeta+k");
  await page.locator("#palette-input").fill("新委托");
  // Capture state during the key event, before any queued timer can run.
  await page.evaluate(() => {
    window.addEventListener("keydown", event => {
      if (event.key === "Enter") {
        window.__intakeOpenedOnEnter = document.getElementById("app").classList.contains("intake-mode")
          && document.activeElement === document.getElementById("composer-ta");
      }
    }, { once: true });
  });
  await page.locator("#palette-input").press("Enter");
  expect(await page.evaluate(() => window.__intakeOpenedOnEnter)).toBe(true);
  await page.locator("#composer-ta").fill("调研 FCode 审计规则并汇总到 research.md");
  await page.locator("#composer-ta").press("Enter");
  await expect(page.locator("[data-intake-start]")).toBeEnabled();
  await page.locator("#composer-open").click();
  await page.locator('[data-work-add="sources"]').click();
  const editor = page.locator("[data-attach-source-input]");
  await editor.fill("https://example.org/reference");
  // Exercise the same deferred repaint used after a pointer interaction.
  await page.evaluate(() => {
    const input = document.querySelector("[data-attach-source-input]");
    window.__markPendingChromeRepaint();
    document.dispatchEvent(new MouseEvent("mouseup"));
    return new Promise(resolve => setTimeout(() => resolve(input === document.activeElement), 10));
  }).then(retained=>expect(retained).toBe(true));
  await editor.press("Enter");
  await expect(page.locator(".attach-source .src-url")).toHaveText("https://example.org/reference");
  await expect(page.locator("#main")).toContainText("1/5 个 URL");
  await expect(editor).toHaveValue("");
  await expect(editor).toBeFocused();
});
