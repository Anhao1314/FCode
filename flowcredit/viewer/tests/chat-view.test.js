import test from "node:test";
import assert from "node:assert/strict";
import { chatMessageHtml } from "../core/chat-view.js";

test("user text and attachment names are escaped", () => {
  const html = chatMessageHtml({
    id: 'm"1',
    role: "user",
    text: "<script>alert(1)</script>",
    attachments: [{ name: "<a>.md" }],
  });
  assert.ok(html.includes("&lt;script&gt;"));
  assert.ok(!html.includes("<script>"));
  assert.ok(html.includes("&lt;a&gt;.md"));
  assert.ok(html.includes('data-msg-id="m&quot;1"'));
});

test("editing a user message swaps in the textarea", () => {
  const html = chatMessageHtml(
    { id: "m1", role: "user", text: "旧消息" },
    "m1",
  );
  assert.ok(html.includes("chat-edit-input"));
  assert.ok(html.includes("保存并重新生成"));
  assert.ok(html.includes("旧消息"));
});

test("assistant text is rendered as markdown with usage", () => {
  const html = chatMessageHtml({
    id: "a1",
    role: "assistant",
    text: "**粗体** 和 `code`",
    status: "ok",
    usage: { total_tokens: 363, cost_microusd: 0 },
    receipt_ref: "ref",
  });
  assert.ok(html.includes("<strong>粗体</strong>"));
  assert.ok(html.includes("<code>code</code>"));
  assert.ok(html.includes("363 tokens"));
  assert.ok(html.includes("已签收据"));
  assert.ok(html.includes("重新生成"));
});

test("an error is escaped and cannot be regenerated", () => {
  const html = chatMessageHtml({
    id: "e1",
    role: "assistant",
    text: "",
    status: "error",
    error: { code: "CHAT_STREAM_FAILED", message: "<boom>" },
  });
  assert.ok(html.includes("CHAT_STREAM_FAILED"));
  assert.ok(html.includes("&lt;boom&gt;"));
  assert.ok(!html.includes("data-chat-regen"));
});

test("a cancelled answer keeps the partial text and can be regenerated", () => {
  const html = chatMessageHtml({
    id: "c1",
    role: "assistant",
    text: "半句",
    status: "cancelled",
  });
  assert.ok(html.includes("已停止生成"));
  assert.ok(html.includes("半句"));
  assert.ok(html.includes("data-chat-regen"));
  assert.ok(html.includes("data-chat-copy"));
});

test("a streaming answer shows the live activity and states the rate-limit wait", () => {
  // 首帧（还没收到任何增量）：正在连接，必须给打字指示。
  const connecting = chatMessageHtml({
    id: "s1",
    role: "assistant",
    text: "",
    status: "streaming",
  });
  assert.ok(connecting.includes("chat-typing"));
  assert.equal((connecting.match(/<i><\/i>/g) || []).length, 5);
  assert.ok(connecting.includes('data-live-phase="connecting"'));
  assert.ok(connecting.includes("正在连接"));
  assert.ok(connecting.includes('data-streaming="1"'));
  assert.ok(!connecting.includes("data-chat-regen"));

  // 等额度窗口：如实报秒数，不画成「正在生成」。
  const quota = chatMessageHtml({
    id: "s2",
    role: "assistant",
    text: "",
    status: "streaming",
    waiting: 7,
  });
  assert.ok(quota.includes('data-live-phase="quota"'));
  assert.ok(quota.includes("等待 7 秒"));
  assert.ok(!quota.includes("chat-typing"));
  assert.ok(quota.includes('data-streaming="1"'));
  assert.ok(!quota.includes("data-chat-regen"));
});

test("extraHtml rides inside the answer, above the actions", () => {
  const html = chatMessageHtml(
    { id: "a1", role: "assistant", text: "回答", status: "ok" },
    null,
    '<div class="run-card" data-run-card="a1"></div>',
  );
  assert.ok(html.includes('data-run-card="a1"'));
  assert.ok(html.indexOf("run-card") < html.indexOf("chat-msg-actions"));
  // A user message has no card slot: it is the model that proposes work.
  const user = chatMessageHtml({ id: "u1", role: "user", text: "问" }, null, "<div></div>");
  assert.ok(!user.includes("<div></div>"));
});

test("assistant 有实时头像，user 只有右对齐气泡", () => {
  const assistant = chatMessageHtml({ id: "a1", role: "assistant", text: "你好", status: "ok" });
  assert.match(assistant, /class="chat-msg-row"/);
  assert.match(assistant, /class="ai-avatar ai-avatar--idle/);
  assert.match(assistant, /--ai-avatar-size:32px/);
  assert.match(assistant, /data-live="1"/);
  assert.doesNotMatch(assistant, /chat-user-avatar/);

  const user = chatMessageHtml({ id: "u1", role: "user", text: "你好" });
  assert.match(user, /class="chat-msg-row user-row"/);
  assert.doesNotMatch(user, /ai-avatar/);
  assert.doesNotMatch(user, /chat-user-avatar/);
});

test("头像状态跟随生成/失败，不只靠消息底色", () => {
  const streaming = chatMessageHtml({ id: "a2", role: "assistant", text: "…", status: "streaming" });
  assert.match(streaming, /chat-msg assistant streaming/);
  assert.match(streaming, /ai-avatar--thinking/);
  assert.match(streaming, /ai-avatar-ring/);

  const failed = chatMessageHtml({
    id: "a3", role: "assistant", text: "", status: "error",
    error: { code: "CHAT_FAILED", message: "boom" },
  });
  assert.match(failed, /chat-msg assistant/);
  assert.match(failed, /chat-error/);
  assert.match(failed, /ai-avatar--bad/);
});

test("agentic chat:有 blocks 的消息按序渲染文本与工具卡", async () => {
  const { chatMessageHtml } = await import("../core/chat-view.js");
  const html = chatMessageHtml({
    id: "a-1", role: "assistant", status: "ok", text: "先看文件。读完了。",
    blocks: [
      { type: "text", text: "先看文件。" },
      { type: "tool", call_id: "c1", name: "read_file", arguments: '{"path":"a"}', status: "ok" },
      { type: "text", text: "读完了。" },
    ],
  });
  assert.match(html, /chat-blocks/);
  const toolIndex = html.indexOf("chat-tool");
  assert.ok(toolIndex > 0, "工具卡必须渲染");
  assert.ok(html.indexOf("先看文件") < toolIndex);
  assert.ok(html.indexOf("读完了") > toolIndex);
});

test("agentic chat:无 blocks 的旧消息保持单段 Markdown", async () => {
  const { chatMessageHtml } = await import("../core/chat-view.js");
  const html = chatMessageHtml({ id: "a-2", role: "assistant", status: "ok", text: "普通回答" });
  assert.ok(!html.includes("chat-tool"));
  assert.match(html, /chat-md/);
});

/* ---------- 用户消息（Kimi 式：只有右对齐气泡） ---------- */

test("用户消息只有右对齐气泡，没有头像", () => {
  const html = chatMessageHtml({ id: "m9", role: "user", text: "你好" });
  assert.match(html, /class="chat-msg-row user-row"/);
  assert.match(html, /chat-msg-row user-row">\s*<div class="chat-bubble">你好</);
  assert.match(html, /data-chat-delegate="m9"/);
  assert.doesNotMatch(html, /chat-user-avatar/);
  assert.doesNotMatch(html, /ai-avatar/);
});

test("不同用户消息都不画头像，但附件仍然可见", () => {
  const a = chatMessageHtml({ id: "a", role: "user", text: "一" });
  const b = chatMessageHtml({ id: "b", role: "user", text: "二", attachments: [{ name: "x.md" }] });
  assert.doesNotMatch(a, /chat-user-avatar|ai-avatar/);
  assert.doesNotMatch(b, /chat-user-avatar|ai-avatar/);
  assert.match(b, /chat-file/);
});

test("编辑态不画头像(编辑框替换整条消息)", () => {
  const html = chatMessageHtml({ id: "m1", role: "user", text: "旧消息" }, "m1");
  assert.doesNotMatch(html, /chat-user-avatar/);
  assert.match(html, /chat-edit-box/);
});

test("历史消息块里的内部 action 协议不会泄露到回答", () => {
  const html = chatMessageHtml({
    id: "a-protocol", role: "assistant", status: "ok", text: "回答正文",
    blocks: [
      { type: "text", text: "回答正文\n\n```fcode_action\n{\"goal\":\"内部协议\"}\n```\n\n仍需显示的说明" },
      { type: "text", text: "```js\nconst visible = true;\n```" },
      { type: "tool", call_id: "c1", name: "read_file", arguments: "{}", status: "ok" },
    ],
  });
  assert.ok(html.includes("回答正文"));
  assert.ok(html.includes("仍需显示的说明"));
  assert.ok(html.includes("const visible = true;"));
  assert.ok(html.includes("data-chat-code-copy"));
  assert.equal((html.match(/chat-code-bar/g) || []).length, 1, "协议块不能留下空代码栏");
  assert.match(html, /<span>js<\/span>/);
  assert.ok(html.includes("chat-tool"));
  assert.doesNotMatch(html, /fcode_action|内部协议|<span>代码<\/span>/);
});

test("流式中未闭合的 action 协议与半截围栏都不会显示", () => {
  const html = chatMessageHtml({
    id: "a-stream-protocol", role: "assistant", status: "streaming",
    text: "开始回答\n```fcode_action\n{\"goal\":\"仍在输出\"}",
    blocks: [{ type: "text", text: "开始回答\n```fcode_action\n{\"goal\":\"仍在输出\"}" }],
  });
  assert.ok(html.includes("开始回答"));
  assert.doesNotMatch(html, /fcode_action|仍在输出/);

  const partial = chatMessageHtml({
    id: "a-stream-partial", role: "assistant", status: "streaming",
    text: "开始回答\n```fcode",
    blocks: [{ type: "text", text: "开始回答\n```fcode" }],
  });
  assert.ok(partial.includes("开始回答"));
  assert.doesNotMatch(partial, /```fcode|fcode/);
});
