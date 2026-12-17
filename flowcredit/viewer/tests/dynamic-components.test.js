import test from "node:test";
import assert from "node:assert/strict";

import {
  renderAssistantMarkdown,
  renderComponentFence,
  validateComponent,
} from "../core/dynamic-components.js";

const fence = (data, closed = true) =>
  renderComponentFence("fcode-ui", JSON.stringify(data), closed);

test("table: 只渲染协议字段，单元格转义", () => {
  const html = fence({
    version: 1, type: "table", title: "结果",
    columns: ["名称", "值"],
    rows: [["<img src=x onerror=alert(1)>", 3], [null, true]],
  });
  assert.match(html, /data-fui-type="table"/);
  assert.match(html, /<th scope="col">名称<\/th>/);
  assert.match(html, /&lt;img src=x onerror=alert\(1\)&gt;/);
  assert.equal(html.includes("<img"), false);
  assert.equal(html.includes("<script"), false);
  assert.match(html, /模型生成 · 未核验/);
});

test("bar/progress/evidence: 数值与文本走固定渲染器", () => {
  const bar = fence({
    version: 1, type: "bar", title: "分布", unit: "次",
    items: [{ label: "A", value: 2 }, { label: "<b>B</b>", value: 1 }],
  });
  assert.match(bar, /fui-bars/);
  assert.match(bar, /最大值 2 次/);
  assert.match(bar, /&lt;b&gt;B&lt;\/b&gt;/);
  const progress = fence({
    version: 1, type: "progress", title: "进度", value: 3, max: 10,
  });
  assert.match(progress, /<progress class="fui-progress" max="10" value="3"/);
  assert.match(progress, /30\.0%/);
  assert.match(progress, /不是 Runtime 实时状态/);
  const evidence = fence({
    version: 1, type: "evidence", title: "依据",
    reference: "docs/a.md", summary: "待核验摘要",
  });
  assert.match(evidence, /待核验引用/);
  assert.match(evidence, /docs\/a\.md/);
});

test("协议拒绝: 未知类型、额外字段、越界数值与超长内容都降级为文本", () => {
  const payloads = [
    { version: 1, type: "html", title: "x" },
    { version: 2, type: "table", title: "x", columns: ["a"], rows: [] },
    { version: 1, type: "table", title: "x", columns: ["a"], rows: [], extra: 1 },
    { version: 1, type: "progress", title: "x", value: 11, max: 10 },
    { version: 1, type: "progress", title: "x", value: 1, max: 10, unit: "u".repeat(25) },
    { version: 1, type: "bar", title: "x", items: [{ label: "a", value: -1 }] },
    { version: 1, type: "evidence", title: "x", reference: "a", summary: "s".repeat(601) },
  ];
  for (const payload of payloads) {
    const html = fence(payload);
    assert.match(html, /组件协议无效，已降级为文本/, JSON.stringify(payload));
    assert.equal(html.includes("fui-card"), false);
  }
});

test("标题中的注入内容保持转义", () => {
  const html = fence({ version: 1, type: "table", title: "<img src=x>", columns: ["a"], rows: [] });
  assert.equal(html.includes("<img"), false);
  assert.match(html, /&lt;img src=x&gt;/);
});

test("超限与未闭合: 超限截断为文本，未闭合不渲染", () => {
  const oversized = renderComponentFence("fcode-ui", "x".repeat(16001), true);
  assert.match(oversized, /组件超过大小限制/);
  assert.match(oversized, /预览已截断/);
  const pending = renderComponentFence("fcode-ui", '{"version":1}', false);
  assert.match(pending, /组件内容尚未闭合/);
  assert.equal(pending.includes("fui-card"), false);
});

test("非 fcode-ui 代码块只是惰性文本，不执行 HTML", () => {
  const html = renderAssistantMarkdown("前\n```html\n<script>alert(1)</script>\n```\n后");
  assert.equal(html.includes("<script"), false);
  assert.match(html, /&lt;script&gt;alert\(1\)&lt;\/script&gt;/);
  assert.match(html, /data-lang="html"/);
});

test("常见语言代码块也带语言/复制栏，并保留打开工作区入口", () => {
  const html = renderAssistantMarkdown("```js\nconst visible = true;\n```");
  assert.match(html, /aw-code-block/);
  assert.match(html, /<span>js<\/span>/);
  assert.match(html, /data-chat-code-copy/);
  assert.match(html, /data-open-artifact-code/);
  assert.match(html, /aw-code-block"><div class="chat-code-wrap"><div class="chat-code-bar">/);
});

test("超长开放代码块:未闭合也不把全文塞进 DOM", () => {
  const text = "```\n" + "a".repeat(70000);
  const html = renderAssistantMarkdown(text);
  assert.match(html, /代码块超过 64 KiB，仅显示前 64 KiB/);
  assert.ok(html.length < 70000, "渲染结果必须被截断");
  assert.equal(html.includes("打开工作区"), false);
  const closed = renderAssistantMarkdown("```js\n" + "b".repeat(70000) + "\n```");
  assert.match(closed, /代码块超过 64 KiB/);
  assert.equal(closed.includes("data-open-artifact-code"), false);
});

test("validateComponent 是纯校验，不依赖渲染副作用", () => {
  assert.equal(validateComponent({ version: 1, type: "table", title: "t", columns: ["a"], rows: [[1]] }), true);
  assert.equal(validateComponent({ version: 1, type: "table", title: "t", columns: [], rows: [] }), false);
});
