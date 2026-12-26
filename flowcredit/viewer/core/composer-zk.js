"use strict";

/* ZCode 式 Composer 纯逻辑层（零 DOM、零请求，Node 可直接单测）。
 *
 * 行为参照本机 ZCode 桌面端解包源码（styles-7PG7NJkP.js）核实：
 *   - Mr = canStop && !hasContent：运行/流式中且输入为空时显示停止方块键；
 *     一旦输入文本或添加附件即切回发送键（ZCode `stn` submitControl）。
 *   - followupMode（'queue' 默认 / 'guide'）：普通 Enter 走默认投递方式，
 *     ⌘Enter（或 Ctrl+Enter）走另一种投递方式，对齐 ZCode `_G` 互换语义：
 *     ZCode 'queue' ↔ 'startNow'；映射到 FCode 真实能力即 'queue'（排队）
 *     ↔ 'steer'（入队后轮次边界优先插话，走 /messages + /steer）。
 *   - Wen 历史插件：输入非空且不在历史浏览态时不劫持 ↑；浏览历史时手动改字
 *     退出历史态；向下越过末条恢复进入历史前的草稿。
 *   - Ltn 历史容量上限 30 条；粘贴纯文本长度 >= 15 KiB（ytn）转 .txt 附件。
 *   - 草稿按 scope（治理会话 / 对话线程 / 运行会话 / 新任务首页）持久化，
 *     切换 scope 不丢草稿，不把已消费发送的文本复活为草稿。
 */

export const LARGE_PASTE_CHARS = 15 * 1024;
export const HISTORY_LIMIT = 30;
export const DRAFT_STORAGE_KEY = "fa.zkDrafts.v1";
export const DRAFT_MAX_SCOPES = 40;
export const DRAFT_TTL_MS = 7 * 24 * 60 * 60 * 1000;
export const FOLLOWUP_STORAGE_KEY = "fa.zkFollowupMode";

/* ------------------------------------------------------------------ */
/* 运行中后续消息投递方式（Enter 默认 / ⌘Enter 切换）                    */
/* ------------------------------------------------------------------ */

export function normalizeFollowupMode(value) {
  return value === "guide" ? "guide" : "queue";
}

/* 返回 'queue'（加入队列）或 'steer'（优先插话）。
   modifierPressed 对应 ⌘（Mac）/ Ctrl（其它平台）。 */
export function followupDelivery(followupMode, modifierPressed = false) {
  const base = normalizeFollowupMode(followupMode) === "guide" ? "steer" : "queue";
  if (!modifierPressed) return base;
  return base === "queue" ? "steer" : "queue";
}

export function followupDeliveryInfo(delivery) {
  if (delivery === "steer") {
    return {
      delivery: "steer",
      label: "优先插话",
      stateText: "⚡ 插话 · 下一轮优先入链",
      hint: "立即入队并在下一轮优先处理",
    };
  }
  return {
    delivery: "queue",
    label: "加入队列",
    stateText: "排队中 · 下一轮入链",
    hint: "按顺序排队，下一轮入链处理",
  };
}

/* 运行中发送键标题：同时说明当前动作与另一种快捷键动作，绝不谎报能力。 */
export function followupSendTitle(delivery) {
  const info = followupDeliveryInfo(delivery);
  const other = delivery === "steer" ? "加入队列" : "优先插话";
  return `${info.label} · ${info.hint}（⌘Enter 改为${other}）`;
}

/* ------------------------------------------------------------------ */
/* Placeholder：仅运行/流式态换成 ZCode 后续输入提示，空闲态原样保留       */
/* ------------------------------------------------------------------ */

export function composerPlaceholder({ mode = "work", running = false, followupMode = "queue", base = "" } = {}) {
  if (mode === "gov" || !running) return String(base || "");
  if (mode === "chat") return "继续输入以排队后续消息，回复结束后自动发送";
  return normalizeFollowupMode(followupMode) === "guide"
    ? "继续输入以引导当前任务（Enter 插话优先）"
    : "继续输入以排队后续修改";
}

/* ------------------------------------------------------------------ */
/* 键盘路由与历史导航（IME 优先；slash/mention/gov 菜单由外层先行处理）     */
/* ------------------------------------------------------------------ */

export function isImeComposing(eventLike = {}, composingFlag = false) {
  return !!(composingFlag || eventLike.isComposing || eventLike.keyCode === 229 || eventLike.which === 229);
}

export function shouldStartHistoryOnUp(text, historyIndex = null) {
  return historyIndex !== null && historyIndex !== undefined
    ? true
    : String(text || "").length === 0;
}

export function historyEntries(list, limit = HISTORY_LIMIT) {
  if (!Array.isArray(list)) return [];
  const clean = list
    .filter(item => typeof item === "string" && item.trim())
    .map(item => item.trim());
  return clean.slice(-Math.max(1, Number(limit) || HISTORY_LIMIT));
}

/* ZCode sen：Up 从末条开始或向前；Down 越末条后 index=null 并恢复 draft。 */
export function stepPromptHistory({ entries = [], index = null, direction = "up", draft = "" } = {}) {
  const list = historyEntries(entries);
  const len = list.length;
  if (!len) return { handled: false, index: null, value: null };
  if (direction === "up") {
    const next = index === null || index === undefined
      ? len - 1
      : Math.max(Number(index) - 1, 0);
    return { handled: true, index: next, value: list[next] };
  }
  if (index === null || index === undefined) {
    return { handled: false, index: null, value: null };
  }
  const current = Math.min(Math.max(Number(index) || 0, 0), len - 1);
  if (current < len - 1) {
    return { handled: true, index: current + 1, value: list[current + 1] };
  }
  return { handled: true, index: null, value: String(draft || "") };
}

/* 非治理、非 slash/mention 菜单打开时的 textarea keydown 决策。 */
export function zkComposerKeyAction(eventLike = {}, ctx = {}) {
  if (isImeComposing(eventLike, ctx.composing)) return { type: "ime" };
  const key = eventLike.key;
  if (ctx.slashOpen && ["ArrowDown", "ArrowUp", "Enter", "Tab", "Escape"].includes(key)) {
    return { type: "delegate-slash" };
  }
  if (key === "Escape") {
    if (ctx.historyIndex !== null && ctx.historyIndex !== undefined) {
      return { type: "history-reset" };
    }
    // 菜单打开时交给全局 Esc 处理器关闭并把焦点还给触发按钮。
    return { type: "none" };
  }
  if (key === "Enter") {
    if (eventLike.shiftKey) return { type: "newline" };
    const mod = !!(eventLike.metaKey || eventLike.ctrlKey);
    const delivery = followupDelivery(ctx.followupMode, mod);
    return { type: "submit", modified: mod, delivery };
  }
  const plainArrow = !eventLike.shiftKey && !eventLike.metaKey && !eventLike.ctrlKey && !eventLike.altKey;
  if (key === "ArrowUp" && plainArrow && ctx.historyAvailable) {
    if (shouldStartHistoryOnUp(ctx.text, ctx.historyIndex ?? null)) return { type: "history-up" };
  }
  if (key === "ArrowDown" && plainArrow && ctx.historyAvailable) {
    if (ctx.historyIndex !== null && ctx.historyIndex !== undefined) return { type: "history-down" };
  }
  return { type: "none" };
}

/* ------------------------------------------------------------------ */
/* 主按钮（发送 / 停止）状态模型                                         */
/* ------------------------------------------------------------------ */

/* ctx: {
 *   mode: 'intake' | 'gov' | 'chat' | 'running' | 'work',
 *   streaming: boolean (chat/gov 流式中),
 *   running: boolean (Work 会话运行中),
 *   stopRequested: boolean (Work 已请求停止),
 *   text: string, attachmentCount: number (仅 chat 模式计入),
 *   healthLive: boolean, followupMode: string, modifierPressed: boolean
 * } */
export function sendButtonModel(ctx = {}) {
  const mode = ctx.mode || "work";
  if (mode === "gov") return { kind: "legacy", paint: "gov", action: "submit-or-stop-gov" };

  const text = String(ctx.text || "");
  const hasText = text.trim().length > 0;
  const atts = mode === "chat" ? Math.max(0, Number(ctx.attachmentCount) || 0) : 0;
  const hasContent = hasText || atts > 0;
  const healthLive = !!ctx.healthLive;

  if (mode === "chat") {
    if (ctx.streaming) {
      if (!hasContent) {
        // 交给 paintSendState()，保留 stopping 期间的禁用与 503 后可重试语义。
        return { kind: "legacy", paint: "chat", intent: "stop", action: "stop-chat", label: "停止生成", icon: "stop" };
      }
      return {
        kind: "send", paint: "custom", source: "chat-followup", action: "chat-followup",
        disabled: !healthLive || !hasContent, icon: "arrow", label: "加入队列",
        title: "排队发送：当前回复结束后自动发出", ariaLabel: "排队发送（当前回复结束后自动发出）",
      };
    }
    return { kind: "legacy", paint: "chat", intent: "send", action: "submit", icon: "arrow", label: "发送消息" };
  }

  if (mode === "running") {
    if (!hasText) {
      const stopRequested = !!ctx.stopRequested;
      const label = stopRequested ? "已请求停止" : "停止运行";
      return {
        kind: "stop", paint: "custom", source: "work", action: "stop-work",
        disabled: stopRequested, icon: "stop", label,
        title: stopRequested ? "已请求停止，等待轮次边界" : "停止运行（轮次边界生效）· ⌘.",
        ariaLabel: label,
      };
    }
    const delivery = followupDelivery(ctx.followupMode, ctx.modifierPressed);
    const info = followupDeliveryInfo(delivery);
    return {
      kind: "send", paint: "custom", source: "work-followup", action: "run-followup",
      delivery, disabled: !healthLive, icon: "arrow", label: info.label,
      title: followupSendTitle(delivery), ariaLabel: `${info.label}（${info.hint}）`,
      hintShortcut: "⌘ Enter",
    };
  }

  // Work 首页 / intake 空闲态：保持原有点击空输入弹提示的可用性（!healthLive 才禁用）。
  return {
    kind: "send", paint: "custom", source: "work-idle", action: "submit",
    disabled: !healthLive, icon: "arrow", label: "发送",
    title: "发送消息（Enter）", ariaLabel: "发送消息",
  };
}

/* ------------------------------------------------------------------ */
/* 对话本地后续队列（FCode chat 流式后端不支持插话时的真实排队层）          */
/* ------------------------------------------------------------------ */

export const CHAT_QUEUE_PAUSE_REASONS = {
  manual: "由于你中断了当前回复，队列已暂停（内容已保留）",
  error: "排队消息未能发出，队列已暂停（内容已保留）",
};

export function normalizeChatQueueState(raw) {
  const base = { items: [], paused: false, pauseReason: "", collapsed: false, editingId: null, detailId: null };
  if (!raw || typeof raw !== "object") return base;
  const items = Array.isArray(raw.items)
    ? raw.items.filter(m => m && typeof m.id === "string" && typeof m.text === "string" && m.text.trim())
      .map(m => ({
        id: m.id,
        text: m.text,
        attachments: Array.isArray(m.attachments)
          ? m.attachments.filter(a => a && a.name).map(a => ({ name: String(a.name), text: String(a.text || "") }))
          : [],
        state: "queued",
      }))
    : [];
  return {
    items,
    paused: !!raw.paused && items.length > 0,
    pauseReason: raw.pauseReason || "",
    collapsed: !!raw.collapsed,
    editingId: typeof raw.editingId === "string" ? raw.editingId : null,
    detailId: typeof raw.detailId === "string" ? raw.detailId : null,
  };
}

/* 队列标题与提示文案（纯函数，供渲染与测试共用）。 */
export function chatQueueHeaderModel(queue, { streaming = false } = {}) {
  const items = (queue && queue.items) || [];
  const count = items.length;
  if (!count) return { count: 0, visible: false, title: "", banner: "", resumeLabel: "" };
  let banner = "";
  let resumeLabel = "";
  if (queue.paused) {
    banner = queue.pauseReason === CHAT_QUEUE_PAUSE_REASONS.error
      ? CHAT_QUEUE_PAUSE_REASONS.error
      : CHAT_QUEUE_PAUSE_REASONS.manual;
    resumeLabel = "继续发送队列";
  }
  return {
    count,
    visible: true,
    title: `待发送消息 · ${count} 条`,
    banner,
    resumeLabel,
    hint: streaming ? "回复结束后按顺序自动发送" : "按顺序自动发送",
  };
}

/* ------------------------------------------------------------------ */
/* 按 scope 持久化的草稿存取（纯函数）                                    */
/* ------------------------------------------------------------------ */

export function parseDraftStore(rawText, now = Date.now(), ttlMs = DRAFT_TTL_MS) {
  let parsed;
  try { parsed = typeof rawText === "string" ? JSON.parse(rawText) : rawText; } catch { return {}; }
  if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) return {};
  const out = {};
  for (const [scope, entry] of Object.entries(parsed)) {
    if (!scope || !entry || typeof entry !== "object") continue;
    const text = typeof entry.text === "string" ? entry.text : "";
    const updatedAt = Number(entry.updatedAt) || 0;
    if (!text.trim() || !updatedAt) continue;
    if (ttlMs > 0 && now - updatedAt > ttlMs) continue;
    out[scope] = { text, updatedAt };
  }
  return out;
}

export function putDraft(store, scope, text, now = Date.now(), maxScopes = DRAFT_MAX_SCOPES) {
  const next = { ...(store && typeof store === "object" ? store : {}) };
  if (!scope) return next;
  if (typeof text !== "string" || !text.trim()) {
    delete next[scope];
    return next;
  }
  next[scope] = { text, updatedAt: now };
  const keys = Object.keys(next);
  if (keys.length > maxScopes) {
    keys.sort((a, b) => (next[a].updatedAt || 0) - (next[b].updatedAt || 0));
    for (const key of keys.slice(0, keys.length - maxScopes)) delete next[key];
  }
  return next;
}

export function dropDraft(store, scope) {
  const next = { ...(store && typeof store === "object" ? store : {}) };
  if (scope) delete next[scope];
  return next;
}

/* ------------------------------------------------------------------ */
/* 剪贴板与拖拽纯逻辑                                                    */
/* ------------------------------------------------------------------ */

export function isLargePasteText(text) {
  return typeof text === "string" && text.length >= LARGE_PASTE_CHARS;
}

/* 对齐 ZCode mtn：表格/Excel 文本优先按普通文本粘贴，不转文件。 */
export function isTabularClipboard(plainText, html = "") {
  const text = String(plainText || "");
  if (!text) return false;
  if (text.includes("\t")) return true;
  const h = String(html || "");
  return /mso-application:excel|Excel\.Sheet|urn:schemas-microsoft-com:office:excel/i.test(h);
}

export function pastedTextFileName(date = new Date()) {
  const d = date instanceof Date && !Number.isNaN(date.getTime()) ? date : new Date(0);
  const pad = n => String(n).padStart(2, "0");
  return `pasted-text-${d.getFullYear()}-${d.getMonth() + 1}-${d.getDate()}-${pad(d.getHours())}-${pad(d.getMinutes())}-${pad(d.getSeconds())}.txt`;
}

/* dataTransfer.types 是 DOMStringList 或数组；判断是否外部文件拖拽。 */
export function hasExternalFilesInDrag(types) {
  if (!types) return false;
  if (typeof types.includes === "function") return types.includes("Files");
  if (typeof types.contains === "function") return types.contains("Files");
  return false;
}

/* 计算拖拽队列插入位置（镜像 app/queue-panel.js 的 queueDropIndex 语义）。 */
export function computeDropIndex(msgs, draggedId, targetId, after) {
  const list = Array.isArray(msgs) ? msgs : [];
  if (!list.some(item => String(item && item.id) === String(draggedId))) return null;
  const remaining = list.filter(item => String(item && item.id) !== String(draggedId));
  const index = remaining.findIndex(item => String(item && item.id) === String(targetId));
  if (index < 0) return null;
  return index + (after ? 1 : 0);
}
