import test from "node:test";
import assert from "node:assert/strict";

import { toolArgsSummary, toolCardHtml, toolBlocksHtml } from "../core/tool-card.js";

const render = text => `<md>${text}</md>`;

test("args 摘要:read_file 显示路径,ls_workspace 显示工作区", () => {
  assert.equal(toolArgsSummary("read_file", '{"path":"src/a.py"}'), "src/a.py");
  assert.equal(toolArgsSummary("ls_workspace", "{}"), "工作区文件");
  assert.equal(toolArgsSummary("other", '{"q":"x"}'), "q=x");
  assert.equal(toolArgsSummary("bad", "not-json"), "not-json");
});

test("工具卡:三态状态点 + 参数/结果/哈希,且全部转义", () => {
  const html = toolCardHtml({
    type: "tool", call_id: "call_1", name: "read_file",
    arguments: '{"path":"<script>alert(1)</script>"}',
    status: "ok", result: { content: "hi <b>" }, result_hash: "abcdef1234567890",
  });
  assert.match(html, /chat-tool ok/);
  assert.match(html, /read_file/);
  assert.ok(!html.includes("<script>"), "参数必须转义");
  assert.match(html, /&lt;script&gt;/);
  assert.match(html, /hash abcdef123456/);
  assert.match(html, /完成/);

  const running = toolCardHtml({ type: "tool", call_id: "c2", name: "ls_workspace",
    arguments: "{}", status: "running" });
  assert.match(running, /chat-tool running/);
  assert.match(running, /运行中/);
});

test("错误工具卡:显示错误码与消息", () => {
  const html = toolCardHtml({ type: "tool", call_id: "c3", name: "write_file",
    arguments: '{"path":"x"}', status: "error",
    error: { code: "TOOL_NOT_REGISTERED", message: "not allowed" } });
  assert.match(html, /TOOL_NOT_REGISTERED/);
  assert.match(html, /失败/);
});

test("等待审批与取消状态使用明确中文，未知状态不暴露枚举", () => {
  const awaiting = toolCardHtml({ type: "tool", call_id: "wait", name: "write_file",
    arguments: '{"path":"x"}', status: "awaiting", approval: { mode: "all", preview: {} } });
  assert.match(awaiting, /等待审批/);
  assert.match(awaiting, /chat-act danger/);
  assert.match(awaiting, /data-tool-deny="wait"/);

  const cancelled = toolCardHtml({ type: "tool", call_id: "stop", name: "shell",
    arguments: "{}", status: "cancelled" });
  assert.match(cancelled, /已取消/);

  const unknown = toolCardHtml({ type: "tool", call_id: "other", name: "shell",
    arguments: "{}", status: "unexpected_enum" });
  assert.match(unknown, /状态未知/);
  assert.doesNotMatch(unknown, />unexpected_enum</);
});

test("browser_act 展示操作前/后两张截图", () => {
  const html = toolCardHtml({
    type: "tool", call_id: "c5", name: "browser_act",
    arguments: '{"action":"click","selector":"#go"}', status: "ok",
    result: {
      title: "Preview", url: "http://127.0.0.1:5173/",
      before: { url: "/api/browser/artifact?path=before.png" },
      after: { url: "/api/browser/artifact?path=after.png" },
    },
  });
  assert.match(html, /chat-browser-pair/);
  assert.match(html, /操作前/);
  assert.match(html, /操作后/);
  assert.match(html, /before\.png/);
  assert.match(html, /after\.png/);
});

test("browser_inspect 的截图作为证据预览，且 URL 转义", () => {
  const html = toolCardHtml({
    type: "tool", call_id: "c4", name: "browser_inspect",
    arguments: '{"url":"http://127.0.0.1:5173/"}', status: "ok",
    result: {
      title: "Preview",
      url: "http://127.0.0.1:5173/",
      screenshot: { url: "/api/browser/artifact?path=a%2Fshot.png" },
    },
  });
  assert.match(html, /chat-browser-shot/);
  assert.match(html, /src="\/api\/browser\/artifact\?path=a%2Fshot\.png"/);
  assert.match(html, /Preview/);
});

test("browser_inspect 接受运行内截图，拒绝跨运行或额外参数", () => {
  const scoped = toolCardHtml({
    type: "tool", call_id: "c4b", name: "browser_inspect",
    arguments: '{"url":"http://127.0.0.1:8665/"}', status: "ok",
    result: {
      title: "Preview",
      screenshot: { url: "/api/browser/artifact?run=run-20261211-aa&path=a%2Fshot.png" },
    },
  });
  assert.match(scoped, /chat-browser-shot/);
  assert.match(scoped, /src="\/api\/browser\/artifact\?run=run-20261211-aa&amp;path=a%2Fshot\.png"/);

  for (const url of [
    "/api/browser/artifact?run=..%2Fother&path=a%2Fshot.png",
    "/api/browser/artifact?run=run-20261211-aa&path=a%2Fshot.png&extra=1",
    "/api/runs/r1/computer-frame?run=run-20261211-aa&path=before.png",
  ]) {
    const html = toolCardHtml({
      type: "tool", call_id: "c4c", name: "browser_inspect",
      arguments: '{"url":"http://127.0.0.1:8665/"}', status: "ok",
      result: { title: "Preview", screenshot: { url } },
    });
    assert.doesNotMatch(html, /chat-browser-shot/, url);
  }
});

test("computer_act 展示电脑截图与应用上下文", () => {
  const html = toolCardHtml({
    type: "tool", call_id: "c6", name: "computer_act",
    arguments: '{"action":"click_element","element_id":"0/1"}', status: "ok",
    result: {
      ok: true, action: "click_element", mode: "desktop",
      app: { name: "TextEdit", bundle_id: "com.apple.TextEdit" },
      window: { title: "未命名" },
      before: { url: "/api/runs/r1/computer-frame?path=before.png" },
      after: { url: "/api/runs/r1/computer-frame?path=after.png" },
    },
  });
  assert.match(html, /chat-browser-pair/);
  assert.match(html, /alt="电脑截图 · 操作前"/);
  assert.match(html, /alt="电脑截图 · 操作后"/);
  assert.match(html, /TextEdit · 未命名/);
});

test("blocks 按序渲染:文本用 markdown,工具用卡片", () => {
  const html = toolBlocksHtml([
    { type: "text", text: "先看文件" },
    { type: "tool", call_id: "c1", name: "read_file", arguments: '{"path":"a"}', status: "ok" },
    { type: "text", text: "看完了" },
  ], render);
  const toolIndex = html.indexOf("chat-tool");
  assert.ok(html.indexOf("<md>先看文件</md>") < toolIndex, "第一段文本在工具卡之前");
  assert.ok(html.indexOf("<md>看完了</md>") > toolIndex, "第二段文本在工具卡之后");
});

test("审批卡预览失败同时识别 preview_error 与 error 并转义", () => {
  const chat = toolCardHtml({
    type: "tool", call_id: "c1", name: "write_file", arguments: '{"path":"a"}',
    status: "awaiting", approval: { mode: "consequential", preview: { preview_error: "超限 <x>" } },
  });
  assert.match(chat, /预览失败：超限 &lt;x&gt;/);
  const edit = toolCardHtml({
    type: "tool", call_id: "c2", name: "edit_file", arguments: '{"path":"a"}',
    status: "awaiting", approval: { mode: "consequential", preview: { error: "SANDBOX_EDIT_ANCHOR_NOT_FOUND: <y>" } },
  });
  assert.match(edit, /预览失败：SANDBOX_EDIT_ANCHOR_NOT_FOUND: &lt;y&gt;/);
});
