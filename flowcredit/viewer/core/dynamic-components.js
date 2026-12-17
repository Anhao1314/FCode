/* DR-03: FCode UI v1, read-only, model-authored data. No executable HTML,
 * remote resources, tool calls, approval controls or Runtime claims.
 * Every payload is validated before reaching a fixed renderer.
 */
import { esc } from "./format.js";
import { chatCodeBlockHtml, renderMarkdown } from "./chat-format.js";

const MAX_PAYLOAD = 16000;
const MAX_CODE = 65536;
const MAX_TEXT = 200;
const MAX_VALUE = 1e12;
const isObj = v => v !== null && typeof v === "object" && !Array.isArray(v);
const string = (v, max = MAX_TEXT) => typeof v === "string" && v.trim().length > 0 && v.length <= max;
const number = v => typeof v === "number" && Number.isFinite(v) && Math.abs(v) <= MAX_VALUE;
const keys = (v, allowed) => isObj(v) && Object.keys(v).every(k => allowed.includes(k));
const cell = v => v === null || typeof v === "boolean" || number(v) || (typeof v === "string" && v.length <= MAX_TEXT);
const base = ["version", "type", "title"];
const exact = (v, fields) => keys(v, [...base, ...fields]);

export function validateComponent(v) {
  if (!isObj(v) || v.version !== 1 || !string(v.title, 120)) return false;
  switch (v.type) {
    case "table":
      return exact(v, ["columns","rows"]) && Array.isArray(v.columns) && v.columns.length >= 1 && v.columns.length <= 6
        && v.columns.every(c => string(c, 80)) && Array.isArray(v.rows) && v.rows.length <= 30
        && v.rows.every(row => Array.isArray(row) && row.length === v.columns.length && row.every(cell));
    case "bar":
      return exact(v, ["unit","items"]) && (v.unit === undefined || string(v.unit, 24))
        && Array.isArray(v.items) && v.items.length >= 1 && v.items.length <= 20
        && v.items.every(i => keys(i, ["label","value"]) && string(i.label, 80) && number(i.value) && i.value >= 0);
    case "progress":
      return exact(v, ["value","max","unit"]) && number(v.value) && number(v.max)
        && v.max > 0 && v.value >= 0 && v.value <= v.max && (v.unit === undefined || string(v.unit, 24));
    case "evidence":
      return exact(v, ["reference","summary"]) && string(v.reference, 180) && string(v.summary, 600);
    default: return false;
  }
}

const fmt = value => esc(value === null ? "未记录" : String(value));
const unit = v => v.unit ? " " + esc(v.unit) : "";
function shell(v, body) {
  return `<section class="fui-card" data-fui-type="${v.type}"><div class="fui-header"><h4 class="fui-title">${esc(v.title)}</h4><span class="fui-source">模型生成 · 未核验</span></div>${body}</section>`;
}

function componentHtml(v) {
  switch (v.type) {
    case "table":
      return shell(v, `<div class="fui-table-scroll" tabindex="0" role="region" aria-label="${esc(v.title)}"><table class="fui-table"><thead><tr>${v.columns.map(c => `<th scope="col">${esc(c)}</th>`).join("")}</tr></thead><tbody>${v.rows.map(row => `<tr>${row.map(x => `<td>${fmt(x)}</td>`).join("")}</tr>`).join("")}</tbody></table></div>${v.rows.length ? "" : '<div class="fui-note">没有数据行</div>'}`);
    case "bar": {
      const max = Math.max(0, ...v.items.map(i => i.value));
      return shell(v, `<div class="fui-note">从零开始 · 最大值 ${fmt(max)}${unit(v)}</div><ul class="fui-bars">${v.items.map(i => `<li><div class="fui-bar-label"><span>${esc(i.label)}</span><b>${fmt(i.value)}${unit(v)}</b></div><div class="fui-bar-track" aria-hidden="true"><div class="fui-bar-fill" style="width:${max ? (i.value / max * 100).toFixed(4) : 0}%"></div></div></li>`).join("")}</ul>`);
    }
    case "progress":
      return shell(v, `<div class="fui-progress-label"><b>${fmt(v.value)} / ${fmt(v.max)}${unit(v)}</b><span>${(v.value / v.max * 100).toFixed(1)}%</span></div><progress class="fui-progress" max="${v.max}" value="${v.value}" aria-label="${esc(v.title)}"></progress><div class="fui-note">模型提供的进度数值，不是 Runtime 实时状态。</div>`);
    case "evidence":
      return shell(v, `<div class="fui-note">待核验引用 · 不代表证据链或验收通过</div><div class="fui-ref">${esc(v.reference)}</div><p class="fui-summary">${esc(v.summary)}</p>`);
  }
}

function fallback(code, reason) {
  const preview = code.slice(0, 2000);
  return `<div class="fui-fallback"><div class="fui-note">${reason} · 原始内容可通过复制回答获取</div><pre class="chat-code"><code>${esc(preview)}${code.length > preview.length ? "\n…（预览已截断）" : ""}</code></pre></div>`;
}

export function renderComponentFence(language, code, closed) {
  if (language !== "fcode-ui") {
    if (code.length > MAX_CODE) {
      const lang = language ? ` data-lang="${esc(language.toLowerCase())}"` : "";
      return `<div class="aw-code-block"><div class="fui-note">代码块超过 64 KiB，仅显示前 64 KiB</div><pre class="chat-code"><code${lang}>${esc(code.slice(0, MAX_CODE))}</code></pre></div>`;
    }
    if (!closed || !language || !/^(md|markdown|html|htm|svg|css|js|javascript|ts|typescript|py|python|json|csv|yaml|yml|rs|c|cpp|sh|bash|sql|text|txt)$/i.test(language)) return null;
    return `<div class="aw-code-block">${chatCodeBlockHtml(language.toLowerCase(), code)}<button class="artifact-open-btn" type="button" data-open-artifact-code>打开工作区</button></div>`;
  }
  if (code.length > MAX_PAYLOAD) return fallback(code, "组件超过大小限制");
  if (!closed) return '<div class="fui-pending">组件内容尚未闭合，暂不渲染</div>';
  try {
    const data = JSON.parse(code);
    if (validateComponent(data)) return componentHtml(data);
  } catch { /* malformed input stays inert */ }
  return fallback(code, "组件协议无效，已降级为文本");
}

export function renderAssistantMarkdown(text) {
  return renderMarkdown(text, renderComponentFence);
}
