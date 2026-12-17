import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";

/* 设计令牌纪律门。
 *
 * 刀 1 把三套拼起来的调色板收敛成「app.css :root 唯一令牌源 + theme-dark.css
 * 唯一主题变体」。这里把那次收敛赖以成立的四条纪律钉成测试，防止回潮：
 *   ① 主按钮只有一种长相——填充只许吃 --accent / --accent-hover；
 *   ② 暗色文件只有令牌，不许再长出逐组件翻面的补丁；
 *   ③ 浅色有的颜色令牌，暗色必须有（否则换主题时那一项保持浅色值）；
 *   ④ 冷灰 / 纯白 / 蓝色这些旧调色板的字面量不得回到样式栈；
 *      黑色半透明只许出现在遮罩与等待条上。
 */

const read = name => readFileSync(new URL(`../${name}`, import.meta.url), "utf8");

/* 加载顺序以 index.html 为准，测试不另抄一份清单。 */
function stack() {
  const html = readFileSync(new URL("../index.html", import.meta.url), "utf8");
  const files = [...html.matchAll(/<link[^>]+href="([^"?]+\.css)(?:\?[^"]*)?"/g)].map(m => m[1]);
  assert.ok(files.length >= 10, `index.html 里只找到 ${files.length} 个样式表`);
  assert.equal(files[0], "app.css", "令牌源必须最先加载");
  assert.equal(files.at(-1), "theme-dark.css", "暗色变体必须最后加载");
  return files;
}

/* 选择器列表只在括号深度为 0 处按逗号切分：:where(a, b) 是一个选择器，不是三个。 */
function splitSelectors(selector) {
  const parts = [];
  let depth = 0;
  let current = "";
  for (const ch of selector) {
    if (ch === "(") depth += 1;
    if (ch === ")") depth -= 1;
    if (ch === "," && depth === 0) { parts.push(current.trim()); current = ""; continue; }
    current += ch;
  }
  parts.push(current.trim());
  return parts;
}

/* 极简规则解析：去注释，按配对花括号切规则，@media 内规则提升到顶层。 */
function rules(css) {
  const out = [];
  const walk = text => {
    let j = 0;
    while (j < text.length) {
      const open = text.indexOf("{", j);
      if (open === -1) break;
      const selector = text.slice(j, open).trim().replace(/\s+/g, " ");
      let depth = 1;
      let k = open + 1;
      while (k < text.length && depth) {
        if (text[k] === "{") depth += 1;
        else if (text[k] === "}") depth -= 1;
        k += 1;
      }
      const body = text.slice(open + 1, k - 1);
      if (selector.startsWith("@media") || selector.startsWith("@supports") || selector.startsWith("@container")) walk(body);
      else if (!selector.startsWith("@")) {
        const props = {};
        for (const d of body.split(";")) {
          const at = d.indexOf(":");
          if (at !== -1) props[d.slice(0, at).trim()] = d.slice(at + 1).trim();
        }
        out.push({ selector, parts: splitSelectors(selector), props, file: "" });
      }
      j = k;
    }
  };
  walk(css.replace(/\/\*[\s\S]*?\*\//g, ""));
  return out;
}

const all = stack().flatMap(file => rules(read(file)).map(r => ({ ...r, file })));

/* 选择器块的声明，键保留 -- 前缀。 */
function tokens(css, selector) {
  const match = rules(css).find(r => r.selector === selector);
  assert.ok(match, `找不到令牌块 ${selector}`);
  return match.props;
}

/* 审批卡的按钮早已改名 .apv-choice → .th-btn.apv-choice-inline（见 app/task-thread.js），
   填充与文字色由 .th-btn.primary 负责（本清单第 3 项），旧的 .apv-choice.primary /
   .apv-choice:first-child 两条规则随死代码清理一起撤掉，这里同步删掉对应条目，
   覆盖范围不变。 */
const PRIMARY = [
  ".a-btn.strong", ".a-btn.primary", ".th-btn.primary", ".send", ".composer .send",
  ".run-card-mode.active", ".run-card .a-btn.primary",
  ".gov-wb-button.strong", ".setpage-done", ".evo-btn.primary", ".sch-actions button", ".proj-submit",
];

test("主按钮只有一种长相：12 个主按钮选择器的填充都吃 --accent", () => {
  for (const target of PRIMARY) {
    const base = all.filter(r => r.parts.includes(target));
    assert.ok(base.length > 0, `找不到 ${target} 的规则——选择器改名了请同步本清单`);
    const fills = base.map(r => r.props.background ?? r.props["background-color"]).filter(Boolean);
    assert.ok(fills.length > 0, `${target} 没有设置填充色`);
    for (const fill of fills) assert.equal(fill, "var(--accent)", `${target} 的填充是 ${fill}`);
    for (const { props } of base) {
      if (props.color) assert.equal(props.color, "var(--text-on-accent)", `${target} 的文字是 ${props.color}`);
    }
    const hovers = all.filter(r => r.parts.some(p => p.startsWith(`${target}:hover`)));
    for (const hover of hovers) {
      const fill = hover.props.background ?? hover.props["background-color"];
      if (fill) assert.equal(fill, "var(--accent-hover)", `${hover.selector} 的填充是 ${fill}`);
    }
  }
});

test("暗色文件只有令牌：不再逐组件翻面", () => {
  const selectors = rules(read("theme-dark.css")).map(r => r.selector);
  assert.deepEqual(selectors, [
    ':root[data-theme="dark"]',
    '[data-theme="dark"] .brand-mark, [data-theme="dark"] .stage-logo',
    '[data-theme="dark"] ::selection',
    '[data-theme="dark"] ::selection:window-inactive',
    'html[data-theme="dark"] body[data-zone="gov"]',
  ]);
});

test("基座层统一去掉按钮的系统默认外观（组件不必各自重置）", () => {
  const merged = Object.assign({}, ...rules(read("app.css")).filter(r => r.selector === "button").map(r => r.props));
  assert.equal(merged.background, "none");
  assert.equal(merged.border, "0");
  assert.equal(merged.appearance, "none");
  assert.equal(merged.color, "inherit");
  assert.ok(!("padding" in merged), "padding 刻意不收：个别按钮仍依赖 UA 内边距");
});

test("浅色有的颜色令牌，暗色必须有", () => {
  const light = tokens(read("app.css"), ":root");
  const dark = tokens(read("theme-dark.css"), ':root[data-theme="dark"]');
  const isAlias = value => /^var\(--[\w-]+\)$/.test(value);
  const isColor = value => /#[0-9a-f]{3,8}|rgba?\(|shadow|ring/i.test(value);
  const missing = Object.entries(light)
    .filter(([key, value]) => key.startsWith("--") && isColor(value) && !isAlias(value) && !dark[key])
    .map(([key]) => key);
  assert.deepEqual(missing, [], `暗色缺令牌：${missing.join(" ")}`);
});

test("退役调色板的字面量不得回到样式栈", () => {
  const PAINT = /^(background|background-color|color|border|border-color|border-(top|right|bottom|left)|outline|fill|stroke)$/;
  /* GOV-UI-07 换成 Kimi 3.2.32 调色板后，#fff / #f5f5f5 / #fbfaf9 已经是
     当前令牌值（只许出现在 app.css / theme-dark.css 的自定义属性里），
     所以这条门改为拦「退役的暖纸 + 赤陶」字面量：它们一旦回到组件里，
     就说明有人在写死颜色而不是吃令牌。 */
  const RETIRED = /#(faf9f5|f0eee6|fffdf9|f5f4ef|141413|ab4f2a|94401f|d97757)\b|rgba\(45, ?36, ?26|rgba\(171, ?79, ?42/i;
  /* 黑色半透明是主题中立的，只许用在"压暗下层"的遮罩上，以及两处有意的暗底。 */
  const BLACK_ALLOWED = /^(::selection|\.html-preview-overlay|\.chat-wait|\.th-delivery-media)|-scrim$/;
  for (const rule of all) {
    for (const [prop, value] of Object.entries(rule.props)) {
      if (!PAINT.test(prop)) continue;
      assert.ok(!RETIRED.test(value), `${rule.file} ${rule.selector} { ${prop}: ${value} } 用了退役调色板字面量`);
      if (/rgba\(0, ?0, ?0,/.test(value)) {
        assert.ok(rule.parts.every(p => BLACK_ALLOWED.test(p)), `${rule.file} ${rule.selector} { ${prop}: ${value} } 黑色字面量只许用于遮罩与等待条`);
      }
    }
  }
});

test("治理区独立主题令牌成对且与 Work 隔离", () => {
  const light = tokens(read("app.css"), 'body[data-zone="gov"]');
  const dark = tokens(read("theme-dark.css"), 'html[data-theme="dark"] body[data-zone="gov"]');
  assert.deepEqual(Object.keys(light).sort(), Object.keys(dark).sort());
  for (const key of ["--canvas", "--accent", "--text-1", "--text-on-accent"]) {
    assert.ok(light[key] && dark[key]);
  }
  assert.ok(Object.keys(light).every(key => key.startsWith("--")));
  assert.ok(Object.keys(dark).every(key => key.startsWith("--")));
});
