import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";

/* 调色板门（Kimi 基线版）。
 *
 * 背景：GOV-UI-07 按用户决定改为「视觉优先」，调色板照抄 Kimi 3.2.32 实测值，
 * 4.5:1 的全局地板因此不再成立——Kimi 自家的三级文字压白底只有 3.31:1，
 * 白字压 KMBlue 只有 3.67:1。本门不再假装守一个守不住的数，改为三件事：
 *
 *   ① 阅读级文字仍然守 4.5:1：--text-1 / --text-2 压在四个面上，以及
 *      --text-on-accent 压在 --accent / --accent-hover 上；
 *   ② 承载语义的墨色档（--ok-ink / --bad-ink / --warn-ink）守 4.5:1——
 *      Kimi 的绿/橙/红只用于填充与圆点，当文字用时走压深的一档；
 *   ③ 其余档位钉死 Kimi 基线值，并给一个防灾地板（2.0:1），
 *      防止"白底白字"这类真正的事故，而不是拦住 Kimi 的设计取值。
 *
 * 改令牌时请同时更新这里的基线表；值来自 /Applications/Kimi.app 3.2.32 的
 * app.asar（out/renderer/assets/common-*.css 的 :root 与 .dark 块）。 */

const read = name => readFileSync(new URL(`../${name}`, import.meta.url), "utf8");

function blockDeclarations(css, selector) {
  const open = css.indexOf(`${selector} {`);
  assert.notEqual(open, -1, `找不到令牌块 ${selector}`);
  let depth = 0;
  let end = open;
  for (let i = css.indexOf("{", open); i < css.length; i += 1) {
    if (css[i] === "{") depth += 1;
    else if (css[i] === "}") { depth -= 1; if (depth === 0) { end = i; break; } }
  }
  const body = css.slice(css.indexOf("{", open) + 1, end).replace(/\/\*[\s\S]*?\*\//g, "");
  const out = {};
  for (const line of body.split(";")) {
    const at = line.indexOf(":");
    if (at === -1) continue;
    out[line.slice(0, at).trim().replace(/^--/, "")] = line.slice(at + 1).trim();
  }
  return out;
}

export function parseColor(value) {
  const hex = value.match(/^#([0-9a-f]{3,8})$/i);
  if (hex) {
    let h = hex[1];
    if (h.length === 3 || h.length === 4) h = h.split("").map(c => c + c).join("");
    const n = [0, 2, 4].map(i => parseInt(h.slice(i, i + 2), 16));
    const alpha = h.length === 8 ? parseInt(h.slice(6, 8), 16) / 255 : 1;
    return [...n, alpha];
  }
  const fn = value.match(/^rgba?\(([^)]+)\)$/i);
  if (fn) {
    const parts = fn[1].split(",").map(p => parseFloat(p));
    return [parts[0], parts[1], parts[2], parts.length > 3 ? parts[3] : 1];
  }
  throw new Error(`无法解析颜色：${value}`);
}

export function flatten(fg, bg) {
  const a = fg[3];
  return [0, 1, 2].map(i => fg[i] * a + bg[i] * (1 - a)).concat(1);
}

export function luminance([r, g, b]) {
  const lin = c => { c /= 255; return c <= 0.03928 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4; };
  return 0.2126 * lin(r) + 0.7152 * lin(g) + 0.0722 * lin(b);
}

export function ratio(fg, bg) {
  const [hi, lo] = [luminance(fg), luminance(bg)].sort((a, b) => b - a);
  return (hi + 0.05) / (lo + 0.05);
}

const FLOOR = 4.5;          /* 阅读级文字与语义墨色 */
const DISASTER = 2.0;       /* Kimi 原值档的防灾地板 */
const SURFACES = ["canvas", "panel", "raised", "inset"];
const READING = ["text-1", "text-2"];
const KIMI_TEXT = ["text-3", "text-4"];
const INKS = ["ok-ink", "bad-ink", "warn-ink"];

function theme(name, file, selector) {
  const tokens = blockDeclarations(read(file), selector);
  const color = key => {
    assert.ok(tokens[key], `${name}：缺令牌 --${key}`);
    return parseColor(tokens[key]);
  };
  const between = (fg, bg) => {
    const b = color(bg);
    return ratio(flatten(color(fg), b), b);
  };
  return {
    name,
    tokens,
    color,
    check(fgKeys, bgKeys, floor) {
      let worst = { ratio: Infinity };
      for (const fg of fgKeys) {
        for (const bg of bgKeys) {
          const value = between(fg, bg);
          if (value < worst.ratio) worst = { fg, bg, ratio: value };
          assert.ok(value >= floor, `${name}：--${fg} 压在 --${bg} 上只有 ${value.toFixed(2)}:1（地板 ${floor}）`);
        }
      }
      return worst;
    },
  };
}

const light = theme("浅色", "app.css", ":root");
const dark = theme("暗色", "theme-dark.css", ':root[data-theme="dark"]');

test("阅读级文字（text-1 / text-2）× 四个面 ≥ 4.5:1", t => {
  for (const current of [light, dark]) {
    const worst = current.check(READING, SURFACES, FLOOR);
    t.diagnostic(`${current.name}阅读文字最低：--${worst.fg} on --${worst.bg} = ${worst.ratio.toFixed(2)}:1`);
  }
});

test("语义墨色档（ok-ink / bad-ink / warn-ink）当文字用 ≥ 4.5:1", t => {
  for (const current of [light, dark]) {
    const worst = current.check(INKS, SURFACES, FLOOR);
    t.diagnostic(`${current.name}墨色最低：--${worst.fg} on --${worst.bg} = ${worst.ratio.toFixed(2)}:1`);
  }
});

test("强调色填充上的文字 ≥ 4.5:1：默认与 hover 两态、两套主题都算", () => {
  for (const current of [light, dark]) {
    const base = current.color("canvas");
    for (const fill of ["accent", "accent-hover"]) {
      const value = ratio(current.color("text-on-accent"), flatten(current.color(fill), base));
      assert.ok(value >= FLOOR, `${current.name}：--text-on-accent 压在 --${fill} 上只有 ${value.toFixed(2)}:1`);
    }
  }
});

test("Kimi 原值文字档（text-3 / text-4）守住防灾地板 2.0:1", t => {
  for (const current of [light, dark]) {
    const worst = current.check(KIMI_TEXT, SURFACES, DISASTER);
    t.diagnostic(`${current.name} Kimi 三/四级文字最低：--${worst.fg} on --${worst.bg} = ${worst.ratio.toFixed(2)}:1（Kimi 原值，不设 4.5）`);
  }
});

/* 基线快照：值与 Kimi 3.2.32 实测一致；改了令牌就要在这里同步，避免悄悄漂移。 */
const BASELINE = {
  浅色: {
    canvas: "#ffffff", panel: "#fbfaf9", raised: "#ffffff", inset: "#f5f5f5",
    line: "rgba(0, 0, 0, .13)", "text-1": "rgba(0, 0, 0, .90)", "text-2": "rgba(0, 0, 0, .60)",
    "text-3": "rgba(0, 0, 0, .45)", "text-4": "rgba(0, 0, 0, .30)",
    accent: "rgba(0, 0, 0, .90)", "text-on-accent": "#ffffff", brand: "#1783ff",
    ok: "#16c456", bad: "#ff3849", warn: "#ff9500", bubble: "#f5f5f5",
  },
  暗色: {
    canvas: "#121212", panel: "#181817", raised: "#1f1f1f", inset: "#1f1f1f",
    line: "rgba(255, 255, 255, .12)", "text-1": "rgba(255, 255, 255, .84)", "text-2": "rgba(255, 255, 255, .56)",
    "text-3": "rgba(255, 255, 255, .42)", "text-4": "rgba(255, 255, 255, .26)",
    accent: "rgba(255, 255, 255, .84)", "text-on-accent": "#121212", brand: "#1a88ff",
    ok: "#16c456", bad: "#ff4756", warn: "#ff9f0a", bubble: "#292929",
  },
};

test("调色板钉死 Kimi 3.2.32 基线：关键令牌不得漂移", () => {
  const norm = v => v.replace(/\s+/g, "");
  for (const current of [light, dark]) {
    for (const [key, expected] of Object.entries(BASELINE[current.name])) {
      assert.ok(current.tokens[key], `${current.name}缺 --${key}`);
      assert.equal(norm(current.tokens[key]), norm(expected), `${current.name} --${key} 偏离 Kimi 基线`);
    }
  }
});

test("两套主题的令牌块齐全：换主题不靠字面量兜底", () => {
  for (const current of [light, dark]) {
    for (const key of ["surface-hover", "surface-selected", "line-soft", "line-strong", "overlay", "focus-ring", "bubble"]) {
      assert.ok(current.tokens[key], `${current.name}缺 --${key}`);
    }
  }
  assert.match(light.tokens["focus-ring"], /solid #1783ff/, "浅色焦点环跟着 --brand（KMBlue）走");
  assert.match(dark.tokens["focus-ring"], /solid #1a88ff/, "深色焦点环跟着 --brand（KMBlue）走");
});
