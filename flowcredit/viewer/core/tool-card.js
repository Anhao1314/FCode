"use strict";

/* 对话内工具卡的纯渲染层。

   数据来自服务端消息的 `blocks`（类型见 chat.py 的投影）：
   - {type:"text", text}          → 普通 Markdown 段落
   - {type:"tool", call_id, name, arguments, round, status,
      result?, result_hash?, trust?, error?}
   渲染保持"证据优先"：工具名与参数直接可见，结果放在展开体里；
   status 是唯一的状态来源；标签只翻译状态，不补写服务端未确认的结果。 */

import { esc } from "./format.js";
import { displayText } from "./render-budget.js";

const STATE_LABEL = {
  running: "运行中",
  ok: "完成",
  error: "失败",
  awaiting: "等待审批",
  cancelled: "已取消",
};

function parseArguments(text) {
  if (!text) return null;
  try {
    const value = JSON.parse(text);
    return value && typeof value === "object" ? value : null;
  } catch {
    return null;
  }
}

/** 一行摘要：read_file 显示路径，ls_workspace 显示"工作区"，其余显示首个键值。 */
export function toolArgsSummary(name, argumentsText) {
  const args = parseArguments(argumentsText);
  if (!args) return String(argumentsText || "").slice(0, 60);
  if (typeof args.path === "string") return displayText(args.path, 300);
  if (name === "ls_workspace") return "工作区文件";
  if (typeof args.command === "string") return displayText([args.command, ...(Array.isArray(args.args) ? args.args : [])].join(" "), 180);
  const first = Object.entries(args)[0];
  if (!first) return "";
  const [key, value] = first;
  const shown = typeof value === "string" ? value : JSON.stringify(value);
  return `${key}=${String(shown).slice(0, 50)}`;
}

function resultText(block) {
  if (block.error) {
    return displayText(`ERROR ${block.error.code || "TOOL_FAILED"}\n${block.error.message || ""}`, 4000);
  }
  if (block.result === undefined) return "";
  // The server already bounded the record while keeping its identity fields
  // (path/bytes/changed/truncated); lay it out without re-cutting the JSON.
  return displayText(JSON.stringify(block.result, null, 2), 24000);
}

const AWAITING_LABEL = { consequential: "关键审批", all: "逐步审批" };

function previewLines(preview) {
  const lines = [];
  if (typeof preview.diff === "string" && preview.diff) {
    lines.push(`<pre class="chat-tool-result">${esc(displayText(preview.diff, 24000))}</pre>`);
    if (preview.additions !== undefined) {
      lines.push(`<div class="chat-tool-meta">+${esc(String(preview.additions))} / −${esc(String(preview.removals ?? 0))}${preview.created ? " · 新建文件" : ""}${preview.truncated ? " · diff 已截断" : ""}</div>`);
    }
  }
  if (preview.argv) {
    const badge = preview.whitelist === "refused"
      ? '<span class="chat-tool-approval-badge refused">白名单外</span>'
      : (preview.readonly ? '<span class="chat-tool-approval-badge">可证只读</span>' : "");
    lines.push(`<div class="chat-tool-meta"><span class="chat-tool-cmd">${esc(preview.argv)}</span> ${badge}</div>`);
    if (preview.cwd) lines.push(`<div class="chat-tool-meta">cwd ${esc(preview.cwd)}</div>`);
    if (preview.whitelist === "refused" && preview.reason) {
      lines.push(`<div class="chat-tool-meta">将被拒绝：${esc(preview.reason)}</div>`);
    }
  }
  if (preview.url) {
    lines.push(`<div class="chat-tool-meta">域名 <span class="chat-tool-approval-badge">${esc(preview.host || "?")}</span> · ${esc(preview.url)}</div>`);
  }
  if (preview.action) {
    lines.push(`<div class="chat-tool-meta">动作 ${esc(preview.action)} · 选择器 <code>${esc(preview.selector || "")}</code></div>`);
  }
  if (preview.note) lines.push(`<div class="chat-tool-meta">${esc(preview.note)}</div>`);
  if (preview.path) lines.push(`<div class="chat-tool-meta">路径 ${esc(preview.path)}${preview.content_chars !== undefined ? ` · ${esc(String(preview.content_chars))} 字符` : ""}</div>`);
  if (preview.arguments) lines.push(`<pre class="chat-tool-result">${esc(displayText(JSON.stringify(preview.arguments, null, 2), 24000))}</pre>`);
  const previewFailure = preview.preview_error || preview.error;
  if (previewFailure) lines.push(`<div class="chat-tool-meta">预览失败：${esc(previewFailure)}</div>`);
  return lines;
}

const COMPUTER_FRAME_ROUTE = /^\/api\/runs\/[A-Za-z0-9][A-Za-z0-9._-]*\/computer-frame$/;

function localShot(url) {
  if (typeof url !== "string" || url.length > 2048 || !url.startsWith("/api/")) return "";
  try {
    const parsed = new URL(url, "http://local.invalid");
    const path = parsed.searchParams.get("path");
    const run = parsed.searchParams.get("run");
    const browserRoute = parsed.pathname === "/api/browser/artifact";
    const routeOk = browserRoute || COMPUTER_FRAME_ROUTE.test(parsed.pathname);
    const keys = [...parsed.searchParams.keys()];
    const runOk = !run || (browserRoute && /^[A-Za-z0-9][A-Za-z0-9._-]{0,199}$/.test(run)
      && run !== "." && run !== ".." && !run.includes(".."));
    const keysOk = keys.length === (run ? 2 : 1)
      && keys.includes("path") && (!run || keys.includes("run"));
    return parsed.origin === "http://local.invalid" && routeOk
      && path && /\.png$/i.test(path) && !path.startsWith("/") && !path.includes("..") && !path.includes("\\")
      && keysOk && runOk && !parsed.hash ? url : "";
  } catch { return ""; }
}

function browserHtml(block) {
  const result = block.result || {};
  const pair = ["before", "after"]
    .map((key, index) => ({ key, shot: result[key], label: index === 0 ? "操作前" : "操作后" }))
    .filter(item => item.shot && localShot(item.shot.url));
  const shots = pair.length ? pair : (result.screenshot && localShot(result.screenshot.url)
    ? [{ key: "screenshot", shot: result.screenshot, label: "页面" }]
    : []);
  if (!shots.length) return "";
  const shotKind = String(block.name || "").startsWith("computer_") ? "电脑截图" : "浏览器截图";
  const figures = shots.map(item => `<figure class="chat-browser-figure">
    <a class="chat-browser-shot" href="${esc(localShot(item.shot.url))}" target="_blank" rel="noreferrer">
      <img src="${esc(localShot(item.shot.url))}" alt="${shotKind} · ${esc(item.label)}" loading="lazy">
    </a>
    <figcaption>${esc(item.label)}</figcaption>
  </figure>`).join("");
  const diff = result.diff || {};
  const diffText = diff.changed === undefined
    ? ""
    : diff.size_changed
      ? "截图尺寸变化"
      : diff.changed
        ? `截图变化 ${diff.ratio === null || diff.ratio === undefined ? "（已变化）" : (diff.ratio * 100).toFixed(2) + "%"}`
        : "截图无变化";
  const domDiff = result.dom_diff
    ? `<details class="chat-browser-diff"><summary>DOM 文本变化</summary><pre>${esc(displayText(result.dom_diff, 12000))}</pre></details>`
    : "";
  const context = result.url
    ? `${result.title || ""}${result.title ? " · " : ""}${result.url}`
    : [result.app && (result.app.name || result.app.bundle_id),
       result.window && result.window.title].filter(Boolean).join(" · ");
  return `<div class="chat-browser-pair">${figures}</div>
  <div class="chat-browser-meta">${esc(context)}${diffText ? (context ? " · " : "") + esc(diffText) : ""}</div>
  ${domDiff}`;
}

function approvalHtml(block) {
  const approval = block.approval || {};
  const preview = approval.preview || {};
  const lines = previewLines(preview);
  const mode = AWAITING_LABEL[approval.mode] || "审批";
  const key = esc(approval.approval_id || "");
  const button = (action, label, style = "") =>
    `<button class="chat-act ${style}" type="button" data-tool-${action}="${esc(block.call_id || "")}" data-tool-approval="${key}">${label}</button>`;
  let actions = "";
  if (approval.checkOnly) {
    actions = button("refresh", "重新核对");
  } else if (!approval.locked) {
    actions = button("allow", "允许", "strong")
      + (approval.canRemember === false ? "" : button("remember", "允许并不再询问（本回合）"))
      + button("deny", "拒绝", "danger");
  }
  return `<div class="chat-tool-approval">
    <div class="chat-tool-approval-head">${esc(mode)} · 这个调用需要你确认</div>
    ${lines.join("")}
    ${approval.notice ? `<div class="chat-tool-meta" role="status">${esc(approval.notice)}</div>` : ""}
    <div class="chat-tool-approval-actions">${actions}</div>
  </div>`;
}

const verb = {
  read_file: "读取", ls_workspace: "列出", search: "搜索", search_workspace: "搜索",
  write_file: "写入", edit_file: "编辑", run_command: "执行", terminal: "执行",
  repo_map: "分析目录", browser_act: "浏览器操作", fetch_url: "访问",
};

function resultLine(block) {
  const r = block.result || {};
  if (block.error) return displayText(block.error.message || block.error.code, 160);
  if (block.status !== "ok") return "";
  if (r.exit_code != null) {
    const line = String(r.stderr || r.stdout || "").trim().split("\n").at(-1);
    return displayText(line, 140);
  }
  if (r.changed === false) return "没有变化";
  if (Number.isSafeInteger(r.additions) && Number.isSafeInteger(r.removals)) return `+${r.additions}  −${r.removals}`;
  if (Array.isArray(r.entries)) return `${r.entries.length} 项${r.truncated ? " · 已截断" : ""}`;
  if (Number.isSafeInteger(r.bytes)) return `${r.bytes.toLocaleString("en-US")} B${r.truncated ? " · 已截断" : ""}`;
  return r.truncated ? "已截断" : "";
}

export function toolCardHtml(block) {
  const status = block.status || "running";
  const exit = block.result?.exit_code;
  let label = Object.hasOwn(STATE_LABEL, status) ? STATE_LABEL[status] : "状态未知";
  if (status === "ok" && Number.isInteger(exit)) label = `退出码 ${exit}`;
  if (status === "denied") label = block.error?.code === "APPROVAL_TIMEOUT" ? "审批超时" : "已拒绝";
  const note = resultLine(block);
  const inline = note && status === "ok" && exit == null;
  const rawArgs = displayText(block.arguments || "{}", 4000);
  const commandFailed = status === "ok" && Number.isInteger(exit) && exit !== 0;
  const args = toolArgsSummary(block.name, block.arguments);
  const body = resultText(block);
  const meta = [
    block.result_hash ? `hash ${String(block.result_hash).slice(0, 12)}…` : "",
    displayText(block.trust, 200),
  ].filter(Boolean).join(" · ");
  const approval = status === "awaiting" ? approvalHtml(block) : "";
  return `<div class="chat-tool ${esc(status)}" data-tool-call="${esc(block.call_id || "")}" data-state="${esc(status)}" role="group" aria-label="${esc(block.name || "tool")} · ${esc(label)}"${status === "running" ? ' aria-busy="true"' : ""}>
    <details class="chat-tool-detail" data-activity-key="tool:${esc(block.call_id || "")}"${commandFailed ? ' data-command-failed="1"' : ""}>
      <summary class="chat-tool-head">
        <span class="chat-tool-dot" aria-hidden="true"></span>
        <span class="chat-tool-name">${esc(Object.hasOwn(verb, block.name) ? verb[block.name] : block.name || "工具")}</span>
        <bdi class="chat-tool-args">${esc(args)}</bdi>
        ${inline ? `<span class="fc-tool-metric">${esc(note)}</span>` : ""}
        <span class="chat-tool-state">${esc(label)}</span>
      </summary>
      <div class="fc-tool-body"><div class="chat-tool-meta">${esc(block.name || "tool")}${Number.isInteger(block.round) ? " · 第 " + block.round + " 轮" : ""}</div>
        <pre class="chat-tool-result">${esc(rawArgs)}</pre>
        ${body ? `<pre class="chat-tool-result">${esc(body)}</pre>` : ""}
        ${meta ? `<div class="chat-tool-meta">${esc(meta)}</div>` : ""}
      </div>
    </details>
    ${note && !inline ? `<div class="fc-tool-note">${esc(note)}</div>` : ""}
    ${approval}
    ${browserHtml(block)}
  </div>`;
}

/** blocks → HTML。文本块用 renderMarkdown 渲染（由调用方传入，保持纯函数）。 */
export function toolBlocksHtml(blocks, renderMarkdown) {
  return (blocks || []).map((block) => {
    if (!block || typeof block !== "object") return "";
    if (block.type === "tool") return toolCardHtml(block);
    return `<div class="chat-md">${renderMarkdown(String(block.text || ""))}</div>`;
  }).join("");
}