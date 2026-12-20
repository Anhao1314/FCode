/* Project only provider-supplied display text and recorded tool events.
   The offsets are Python Unicode code points, not UTF-16 positions. */
import { esc, num } from "./format.js";
import { DISPLAY_LIMITS, displayText } from "./render-budget.js";
import { toolCardHtml } from "./tool-card.js";

export function reasoningParts(message) {
  const raw = String(message.reasoning || "");
  if (!raw) return new Map();
  const points = Array.from(raw.slice(0, DISPLAY_LIMITS.reason * 2)).slice(0, DISPLAY_LIMITS.reason);
  const clipped = raw.length > points.join("").length;
  const parts = new Map();
  let start = 0, at = 0;
  function take(end) {
    if (end > start) {
      const suffix = clipped && end === points.length ? "\n…（显示已截断）" : "";
      parts.set(at, points.slice(start, end).join("") + suffix);
      start = end;
    }
  }
  const blocks = Array.isArray(message.blocks) ? message.blocks : [];
  for (const [i, block] of blocks.entries()) {
    if (block?.type !== "tool") continue;
    const n = block.reasoning_end;
    // Historical records have only one aggregate field. Do not guess where
    // to split them, even when a tool was called.
    if (!Number.isSafeInteger(n) || n < start) {
      return raw ? new Map([[0, displayText(raw, DISPLAY_LIMITS.reason)]]) : new Map();
    }
    take(Math.min(n, points.length));
    at = i + 1;
  }
  take(points.length);
  return parts;
}

function thought(id, index, text, active) {
  return `<details class="chat-reasoning" data-activity-key="reasoning:${id}:${index}" data-reason-index="${index}"${active ? ' data-active="1" open' : ""}>
    <summary><span class="chat-reasoning-indicator" aria-hidden="true"></span><span data-reasoning-label>${active ? "正在思考" : "思考过程"}</span></summary>
    <pre class="chat-reasoning-text" dir="auto">${esc(text)}</pre></details>`;
}

export function fileMark(path) {
  const ext = /\.([a-z0-9]{1,6})$/i.exec(String(path))?.[1]?.toUpperCase() || "FILE";
  return `<span class="fc-file-mark" aria-hidden="true">${esc(ext)}</span>`;
}

function receipts(tools) { return fileReceiptsHtml(tools); }

/* The file-write receipts, derived from every tool block shown for a message.
 * Exported so the long-message display path (render-budget) can keep the same
 * delivery summary when ordinary tool cards are omitted for space. */
export function fileReceiptsHtml(blocks) {
  const tools = (blocks || []).filter(b => b && b.type === "tool");
  const files = new Map();
  for (const t of tools) {
    const r = t.result;
    if (t.status !== "ok" || !["write_file","edit_file"].includes(t.name)
        || r?.changed === false || typeof r?.path !== "string" || !r.path) continue;
    files.set(r.path, r);
  }
  if (!files.size) return "";
  return `<section class="fc-receipts" aria-label="文件写入记录"><div class="fc-files-head">写入记录 · ${files.size} 个文件</div>${[...files].map(([path, r]) =>
    `<div class="fc-file">${fileMark(path)}<div><bdi>${esc(path)}</bdi><small>${Number.isSafeInteger(r.bytes) && r.bytes >= 0 ? num(r.bytes) + " B · " : ""}尚未独立验收</small></div><button type="button" class="chat-act" data-path-copy="${esc(path)}">复制路径</button></div>`).join("")}</section>`;
}

export function conversationHtml(message, blocks, render, phase) {
  const id = esc(message.id);
  const parts = reasoningParts(message);
  const tools = blocks.filter(b => b.type === "tool");
  const busy = tools.some(t => ["running","awaiting"].includes(t.status));
  const attention = tools.some(t => t.status !== "ok" || Number(t.result?.exit_code || 0) !== 0);
  const last = blocks.findLastIndex(b => b.type === "tool");
  const streaming = message.status === "streaming";
  const history = [], answer = [];
  const activeIndex = phase === "reasoning" ? [...parts.keys()].at(-1) : -1;
  for (let i = 0; i <= blocks.length; i++) {
    const target = i <= last ? history : answer;
    if (parts.has(i)) target.push(thought(id, i, parts.get(i), i === activeIndex));
    const b = blocks[i];
    if (b?.type === "tool") target.push(toolCardHtml(b));
    if (b?.type === "text" && b.text) target.push(`<div class="chat-md">${render(b.text)}</div>`);
  }
  if (!blocks.length && message.text) answer.push(`<div class="chat-md">${render(message.text)}</div>`);
  if (!tools.length) return answer.join("");
  const expand = streaming || attention || message.status !== "ok" || !answer.length;
  const waiting = tools.some(t => t.status === "awaiting");
  const label = waiting ? "等待审批" : busy ? "正在调用" : attention ? "有调用需核对" : "调用记录";
  const ms = message.usage?.latency_ms;
  const duration = !streaming && Number.isFinite(ms) && ms > 0
    ? `<span class="fc-duration">本轮 ${Math.max(.1, Math.round(ms / 100) / 10)} 秒</span>` : "";
  return `<details class="fc-chain" data-activity-key="chain:${id}"${expand ? " open" : ""}${waiting ? ' data-approval="1"' : ""}>
    <summary><span class="fc-chain-icon" aria-hidden="true"></span><span>${label}</span><span class="fc-count">${tools.length} 次</span>${duration}</summary>
    <div class="fc-steps">${history.join("")}</div></details>${answer.join("")}${receipts(tools)}`;
}
