"use strict";

/* ZCode 式 Composer 结构、交互与运行逻辑控制器（FCode 适配层）。
 *
 * 分工原则：
 *   - 结构/运行逻辑学 ZCode（解包桌面端核实）：上方 dock（队列托盘 + 状态胶囊行）
 *     → 输入卡（top 上下文与附件区 / 编辑区 / leading-trailing 工具条），运行中
 *     空输入显示方块停止键、输入后切回发送键，Enter 默认投递与 ⌘Enter 投递互换。
 *   - 视觉元素学 Kimi（--raised/--inset/--accent/--brand 令牌、圆角胶囊、柔和阴影、
 *     墨色发送圆钮）；全部颜色消费令牌，自动适配浅色 / 暗色 / Gov。
 *   - 不触碰后端治理与审批语义，不伪造模型或能力：Work 队列继续读写服务端队列，
 *     插话走真实 /messages + /steer；FCode Chat 流式后端不支持插话，因此在本地做
 *     真实「回复结束后自动发送」的排队层，手动停止即暂停并保留内容（不自动误发）。
 */

import {
  followupDelivery, followupDeliveryInfo, composerPlaceholder,
  historyEntries, stepPromptHistory, zkComposerKeyAction, sendButtonModel,
  normalizeChatQueueState, chatQueueHeaderModel, CHAT_QUEUE_PAUSE_REASONS,
  parseDraftStore, putDraft, dropDraft,
  isLargePasteText, isTabularClipboard, pastedTextFileName, hasExternalFilesInDrag,
  computeDropIndex,
  DRAFT_STORAGE_KEY, FOLLOWUP_STORAGE_KEY,
} from "../core/composer-zk.js";
import { queueMove } from "./queue-panel.js";

const SVG_ATTR = 'viewBox="0 0 16 16" width="14" height="14" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"';
const ICONS = {
  spark: `<svg ${SVG_ATTR}><path d="M8 2.2l1.3 3.8L13 7.3l-3.7 1.3L8 12.4l-1.3-3.8L3 7.3l3.7-1.3z"/></svg>`,
  clip: `<svg ${SVG_ATTR}><path d="M10.8 4.6L6.4 9a1.6 1.6 0 002.3 2.3l4.1-4.1a3.3 3.3 0 00-4.7-4.7L4 6.6a4.7 4.7 0 006.7 6.7l3-3"/></svg>`,
  bolt: `<svg ${SVG_ATTR}><path d="M9.3 2L4 9h3.6L6.7 14 12 7H8.4z"/></svg>`,
  swap: `<svg ${SVG_ATTR}><path d="M3 6h10M10.5 3.5L13 6l-2.5 2.5M13 10H3M5.5 7.5L3 10l2.5 2.5"/></svg>`,
  drop: `<svg viewBox="0 0 20 20" width="22" height="22" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M10 3v10M6 9l4 4 4-4M4 16h12"/></svg>`,
  stop: `<span class="stop-glyph"></span>`,
  arrow: `<span data-doodle="arrow-up"></span>`,
};

function safeJsonParse(text, fallback) {
  try { return text ? JSON.parse(text) : fallback; } catch { return fallback; }
}

function escapeHtml(value, esc) {
  return typeof esc === "function" ? esc(value) : String(value == null ? "" : value)
    .replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;");
}

export function mountZkComposer(deps) {
  const doc = document;
  const win = window;
  const ta = doc.getElementById("composer-ta");
  const box = doc.getElementById("composer-box");
  const composerEl = box && box.closest(".composer");
  const bar = box && box.querySelector(".composer-bar");
  const sendBtn = doc.getElementById("send");
  const runChip = doc.getElementById("run-chip");
  const ctxRing = doc.getElementById("ctx-ring");
  const addMenu = doc.getElementById("composer-add-menu");
  const mainEl = doc.getElementById("main");
  const esc = deps.esc || (v => String(v == null ? "" : v));
  if (!ta || !box || !composerEl || !bar || !sendBtn) return null;

  composerEl.classList.add("zk-composer");
  // ZCode 工具栏响应式：输入卡窄于 460px 时把模式/权限文字收成图标胶囊，保持单行不折行。
  if (typeof ResizeObserver !== "undefined") {
    const compactObserver = new ResizeObserver(entries => {
      for (const entry of entries) {
        const w = entry.contentRect ? entry.contentRect.width : box.getBoundingClientRect().width;
        composerEl.classList.toggle("zk-compact", w > 0 && w < 460);
      }
    });
    compactObserver.observe(box);
  }
  box.setAttribute("data-testid", "composer-surface");

  /* ---------------- 1. 构建 ZCode 分层骨架 ---------------- */
  // dock 放在 .composer 内、#composer-box 上方：.composer 作为整体在首页舞台
  // #stage-dock 与底栏 .composer-wrap 之间搬移时，dock 与输入卡永远一起走。
  const dock = doc.createElement("div");
  dock.className = "zk-composer-dock";
  dock.id = "zk-composer-dock";
  dock.hidden = true;

  const chatQueueEl = doc.createElement("div");
  chatQueueEl.id = "zk-chat-queue";
  chatQueueEl.className = "zk-chat-queue";
  chatQueueEl.hidden = true;

  const workNoticeEl = doc.createElement("div");
  workNoticeEl.id = "zk-work-queue-notice";
  workNoticeEl.className = "zk-queue-notice";
  workNoticeEl.hidden = true;
  workNoticeEl.setAttribute("role", "status");

  const statusRow = doc.createElement("div");
  statusRow.className = "zk-status-row";
  statusRow.id = "zk-status-row";
  statusRow.hidden = true;

  // 状态胶囊渲染放独立子容器，绝不动 #run-chip 节点本身（app.js 直接操作它）。
  const statusExtra = doc.createElement("div");
  statusExtra.className = "zk-status-extra";
  statusExtra.id = "zk-status-extra";

  composerEl.insertBefore(dock, box);
  dock.appendChild(workNoticeEl);
  dock.appendChild(chatQueueEl);

  // 把 #run-chip 收编进状态行作为 activity 胶囊（保留 id / #run-chip-text / 点击 stopRun）。
  if (runChip) {
    statusRow.appendChild(runChip);
    runChip.classList.add("zk-status-chip");
  }
  statusRow.appendChild(statusExtra);
  dock.appendChild(statusRow);

  // 拖拽覆盖层与上下文容量弹层放进输入卡内部（absolute 定位，不撑开布局）。
  const dropOverlay = doc.createElement("div");
  dropOverlay.className = "zk-drop-overlay";
  dropOverlay.id = "zk-drop-overlay";
  dropOverlay.hidden = true;
  dropOverlay.innerHTML = `<div class="zk-drop-pill">${ICONS.drop}<span id="zk-drop-label">松开以添加附件</span></div>`;
  box.insertBefore(dropOverlay, box.firstChild);

  const ctxPopover = doc.createElement("div");
  ctxPopover.className = "zk-ctx-popover";
  ctxPopover.id = "zk-ctx-popover";
  ctxPopover.setAttribute("role", "dialog");
  ctxPopover.setAttribute("aria-label", "上下文容量详情");
  ctxPopover.hidden = true;
  box.appendChild(ctxPopover);

  // 确保上下文环可键盘触发，且不改内部 svg / 不加 .ctx-pct（e2e 硬契约）。
  if (ctxRing) {
    ctxRing.setAttribute("role", "button");
    ctxRing.setAttribute("tabindex", "0");
    ctxRing.setAttribute("aria-haspopup", "dialog");
    ctxRing.setAttribute("aria-expanded", "false");
  }

  /* ---------------- 2. 状态存储：草稿 / followupMode / 历史 / 本地队列 ---------------- */
  const readStorage = key => {
    try { return win.localStorage.getItem(key); } catch { return null; }
  };
  const writeStorage = (key, value) => {
    try { win.localStorage.setItem(key, value); } catch { /* quota */ }
  };

  let draftStore = parseDraftStore(readStorage(DRAFT_STORAGE_KEY));
  // 首次挂载的草稿恢复要等 boot 定稿（booted="1"）之后再应用：boot 的 renderMode("work")
  // 会在挂载后把 composer 打回首页，若此刻已灌入旧草稿就会被这次清空覆盖。
  let pendingInitialDraft = null;
  let draftSaveTimer = 0;
  let activeScopeKey = null;
  const lastTextByScope = new Map();

  const persistDraftNow = () => {
    clearTimeout(draftSaveTimer);
    draftSaveTimer = 0;
    writeStorage(DRAFT_STORAGE_KEY, JSON.stringify(draftStore));
  };
  const scheduleDraftSave = () => {
    clearTimeout(draftSaveTimer);
    draftSaveTimer = setTimeout(persistDraftNow, 160);
  };

  let followupMode = "queue";
  try { followupMode = readStorage(FOLLOWUP_STORAGE_KEY) === "guide" ? "guide" : "queue"; } catch { /* ignore */ }
  let modifierPressed = false;
  let composing = false;

  // ZCode Wen 历史状态
  let zkHistoryIndex = null;
  let zkDraftBeforeHistory = "";
  let suppressNextHistoryReset = false;

  // 对话本地后续队列：按线程 id 隔离；新对话首轮流式期间 chat.current.id 尚未生成，
  // 用 pendingNewChatQueue 承接并在 threadId 首次出现时迁移，绝不跨线程串发。
  const chatQueues = new Map();
  let pendingNewChatQueue = normalizeChatQueueState(null);

  function chatQueueKeyForCurrent() {
    const rt = deps.getRuntime();
    const id = rt.chatThreadId || "new";
    return id === "new" ? "__pending_new__" : `chat:${id}`;
  }

  function migratePendingIfNeeded(rt) {
    if (rt.chatThreadId && pendingNewChatQueue.items.length) {
      const key = `chat:${rt.chatThreadId}`;
      const existing = chatQueues.get(key) || normalizeChatQueueState(null);
      existing.items.push(...pendingNewChatQueue.items);
      pendingNewChatQueue = normalizeChatQueueState(null);
      chatQueues.set(key, existing);
    } else if (rt.chatThreadId && pendingNewChatQueue.paused) {
      pendingNewChatQueue.paused = false;
      pendingNewChatQueue.pauseReason = "";
    }
  }

  function activeChatQueue(create = false) {
    const rt = deps.getRuntime();
    migratePendingIfNeeded(rt);
    if (!rt.chatThreadId) return pendingNewChatQueue;
    const key = `chat:${rt.chatThreadId}`;
    if (!chatQueues.has(key) && create) chatQueues.set(key, normalizeChatQueueState(null));
    return chatQueues.get(key) || null;
  }

  /* ---------------- 3. 草稿读写 ---------------- */
  function scopeKeyNow() {
    return deps.getDraftScope().key;
  }

  function flushDraftNow() {
    if (activeScopeKey === null) return;
    draftStore = putDraft(draftStore, activeScopeKey, ta.value, Date.now());
    persistDraftNow();
  }

  function syncDraftScope() {
    const nextKey = scopeKeyNow();
    if (activeScopeKey === nextKey) return false;
    const prevKey = activeScopeKey;
    // draftStore 已在每次 input 与 blur 时写入最新值；切走时绝不拿当前 ta.value 覆盖旧 scope
    // （此时 newChat / switchToChat 往往已同步把 ta.value 清空或换成新 scope 的值）。
    if (prevKey === null) {
      // 首次初始化：仅当输入框为空时恢复已存草稿（尊重页面挂载时预填的内容）。
      const savedInitial = draftStore[nextKey] ? draftStore[nextKey].text : "";
      activeScopeKey = nextKey;
      zkHistoryIndex = null;
      if (!ta.value && savedInitial) {
        if (doc.body && doc.body.dataset && doc.body.dataset.booted === "1") setTextareaValue(savedInitial, { fireInput: false });
        else pendingInitialDraft = { key: nextKey, text: savedInitial };
      }
    } else {
      activeScopeKey = nextKey; // 先切换 key，避免 setTextareaValue 回写旧 key
      const saved = draftStore[nextKey] ? draftStore[nextKey].text : "";
      setTextareaValue(saved, { fireInput: false });
      lastTextByScope.set(nextKey, ta.value);
      return true;
    }
    activeScopeKey = nextKey;
    zkHistoryIndex = null;
    lastTextByScope.set(nextKey, ta.value);
    return true;
  }

  function applyPendingInitialDraft() {
    if (!pendingInitialDraft) return;
    if (!(doc.body && doc.body.dataset && doc.body.dataset.booted === "1")) return;
    const { key, text } = pendingInitialDraft;
    pendingInitialDraft = null;
    if (scopeKeyNow() !== key) return;  // 用户已经切到别的会话，不往新 scope 里灌旧草稿
    if (ta.value) return;               // 用户已经开始输入，不覆盖
    if (text) setTextareaValue(text, { fireInput: false });
  }

  function setTextareaValue(value, { fireInput = false } = {}) {
    const next = String(value == null ? "" : value);
    if (ta.value !== next) ta.value = next;
    deps.autosize(ta);
    if (fireInput) ta.dispatchEvent(new Event("input", { bubbles: true }));
    if (activeScopeKey) lastTextByScope.set(activeScopeKey, next);
  }

  /* ---------------- 4. 主按钮状态与投递 ---------------- */
  function currentModeInfo() {
    const rt = deps.getRuntime();
    if (deps.isGovActive()) return { mode: "gov", rt };
    if (rt.chatActive) return { mode: "chat", rt };
    if (deps.isIntakeActive()) return { mode: "intake", rt };
    if (rt.sessionRunning) return { mode: "running", rt };
    return { mode: "work", rt };
  }

  function computeSendModel() {
    const { mode, rt } = currentModeInfo();
    return {
      model: sendButtonModel({
        mode,
        streaming: !!rt.chatStreaming || (mode === "gov" && !!rt.govStreaming),
        running: !!rt.sessionRunning,
        stopRequested: !!rt.sessionStopRequested,
        text: ta.value,
        attachmentCount: mode === "chat" ? (deps.getChatAttachmentCount() || 0) : 0,
        healthLive: !!(deps.getHealth() && deps.getHealth().live),
        followupMode,
        modifierPressed,
      }),
      mode, rt,
    };
  }

  let lastPrimarySig = "";
  let lastChatPaintSig = "";
  function paintCustomButton(model) {
    const sig = JSON.stringify([model.kind, model.action, !!model.disabled, model.label, model.title, model.icon]);
    if (sig === lastPrimarySig) return;
    lastPrimarySig = sig;
    sendBtn.classList.toggle("stop", model.kind === "stop");
    sendBtn.disabled = !!model.disabled;
    sendBtn.title = model.title || "";
    sendBtn.setAttribute("aria-label", model.ariaLabel || model.title || model.label || "");
    sendBtn.innerHTML = model.icon === "stop" ? ICONS.stop : ICONS.arrow;
    if (model.icon !== "stop") deps.hydrateDoodles(sendBtn);
    sendBtn.dataset.zkPrimaryAction = model.action || "";
    if (model.action === "run-followup") sendBtn.setAttribute("aria-keyshortcuts", "Enter Meta+Enter");
    else sendBtn.removeAttribute("aria-keyshortcuts");
  }

  function syncPrimaryButton(force = false) {
    const { model, mode, rt } = computeSendModel();
    if (model.paint === "gov") {
      // 治理态完全交给 paintGovInput（gov keydown/输入处理未改）。
      lastPrimarySig = "";
      sendBtn.dataset.zkPrimaryAction = "legacy-gov";
      deps.paintGovInput();
      return model;
    }
    if (model.paint === "chat") {
      // chat-ui 的 paintSendState 自己会在 streaming → stopping 变化时重绘；这里只在
      // 可见状态变化或按钮外观与当前模型不一致时补漆，避免 280ms 重写 innerHTML。
      const sig = JSON.stringify([
        model.intent, !!rt.chatStreaming, ta.value.trim().length > 0,
        deps.getChatAttachmentCount() || 0, !!(deps.getHealth() && deps.getHealth().live),
      ]);
      const looksStop = sendBtn.classList.contains("stop");
      const wantStop = model.intent === "stop";
      if (sig !== lastChatPaintSig || looksStop !== wantStop) {
        lastChatPaintSig = sig;
        deps.paintChatSend();
      }
      sendBtn.dataset.zkPrimaryAction = model.action || "submit";
      return model;
    }
    paintCustomButton(model);
    if (force) lastPrimarySig = "";
    return model;
  }

  function paintPlaceholder() {
    const { mode, rt } = currentModeInfo();
    const isProc = mode === "running" || (mode === "chat" && !!rt.chatStreaming);
    if (mode === "gov") return;
    if (isProc) {
      const next = composerPlaceholder({ mode, running: true, followupMode, base: ta.placeholder });
      if (ta.placeholder !== next) ta.placeholder = next;
      box.setAttribute("data-input-routing", mode === "chat" ? "chat-queue" : normalizeRoutingLabel());
      return;
    }
    box.setAttribute("data-input-routing", "startNow");
    const base = deps.getIdlePlaceholder();
    if (ta.placeholder !== base) ta.placeholder = base;
  }

  function normalizeRoutingLabel() {
    return normalizeFollowupModeSafe(followupMode) === "guide" ? "guide" : "enqueue";
  }
  function normalizeFollowupModeSafe(v) { return v === "guide" ? "guide" : "queue"; }

  function pushPromptHistory(text) {
    const trimmed = String(text || "").trim();
    if (!trimmed || trimmed.startsWith("/")) return;
    deps.pushHistory(trimmed);
    zkHistoryIndex = null;
  }

  function afterLegacySubmit(scopeBefore) {
    const scopeNow = scopeKeyNow();
    if (ta.value.trim() === "") {
      // 输入已消费清空：该 scope 草稿一并删除，不在下次进入时复活已发送内容。
      draftStore = dropDraft(draftStore, scopeBefore);
      draftStore = dropDraft(draftStore, scopeNow);
      lastTextByScope.set(scopeBefore, "");
    } else if (scopeNow === scopeBefore) {
      // 分流进入确认页保留了文本：保留草稿。
      draftStore = putDraft(draftStore, scopeNow, ta.value, Date.now());
    }
    lastTextByScope.set(scopeNow, ta.value);
    persistDraftNow();
    syncAll();
  }

  function runLegacySubmitWithBookkeeping() {
    const scopeBefore = scopeKeyNow();
    const textBefore = ta.value;
    pushPromptHistory(textBefore);
    const ret = deps.composerSubmit();
    zkHistoryIndex = null;
    Promise.resolve(ret).then(() => afterLegacySubmit(scopeBefore), () => afterLegacySubmit(scopeBefore));
    syncAll();
  }

  /* ---------------- 5. 运行中后续消息提交（键盘与按钮共用） ---------------- */
  function submitRunningFollowup(delivery) {
    const text = ta.value.trim();
    if (!text) return false;
    pushPromptHistory(text);
    zkHistoryIndex = null;
    const scope = scopeKeyNow();
    // sendOperatorMessage 内部先同步读取 ta.value 并清空，再异步 POST；因此先调用它再清草稿。
    const ret = deps.sendOperatorFollowUp(delivery === "steer" ? "steer" : "queue");
    draftStore = dropDraft(draftStore, scope);
    lastTextByScope.set(scope, "");
    persistDraftNow();
    Promise.resolve(ret).then(() => {
      draftStore = dropDraft(draftStore, scope);
      persistDraftNow();
      syncAll();
    });
    syncAll();
    return true;
  }

  function markManualChatPause() {
    const rt = deps.getRuntime();
    if (!rt.chatActive) return;
    const queue = activeChatQueue(false);
    if (queue && queue.items.length) {
      queue.paused = true;
      queue.pauseReason = CHAT_QUEUE_PAUSE_REASONS.manual;
      queue.inFlightId = null;
      renderChatQueue();
    }
  }

  function submitChatFollowupFromInput() {
    const rt = deps.getRuntime();
    if (!rt.chatStreaming) return false;
    const text = ta.value;
    const trimmed = text.trim();
    const attachments = deps.getChatAttachments().map(a => ({ name: a.name, text: a.text }));
    if (!trimmed && !attachments.length) return false;
    pushPromptHistory(trimmed || attachments.map(a => a.name).join(", "));
    const queue = activeChatQueue(true);
    queue.paused = false;
    queue.pauseReason = "";
    queue.items.push({
      id: `cq-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 7)}`,
      text: trimmed,
      attachments,
      state: "queued",
    });
    // 清空输入与附件，光标留在输入框方便继续下一条。
    deps.setChatAttachments([]);
    ta.value = "";
    deps.autosize(ta);
    draftStore = dropDraft(draftStore, scopeKeyNow());
    lastTextByScope.set(scopeKeyNow(), "");
    persistDraftNow();
    zkHistoryIndex = null;
    renderChatQueue();
    syncAll();
    ta.focus({ preventScroll: true });
    return true;
  }

  function handlePrimaryClick(event) {
    const { mode } = currentModeInfo();
    if (mode === "gov") return false; // 交回 app.js 原有点击分支
    const { model } = computeSendModel();
    if (model.kind === "stop") {
      if (model.action === "stop-chat") { markManualChatPause(); deps.stopChat(); }
      else if (model.action === "stop-work") deps.stopRun();
      syncAll();
      return true;
    }
    if (model.paint === "chat") {
      if (model.intent === "stop") {
        // 流式空输入（含审批等待、停止中重试前）：沿用原 chat 停止逻辑与可重试语义。
        markManualChatPause();
        deps.stopChat();
        syncAll();
        return true;
      }
      // chat 空闲发送：与原 #send 点击一致（composerSubmit → Chat 发送 + 历史/草稿记账）。
      runLegacySubmitWithBookkeeping();
      return true;
    }
    if (model.action === "chat-followup") {
      if (!model.disabled) submitChatFollowupFromInput();
      return true;
    }
    if (model.action === "run-followup") {
      if (model.disabled) return true;
      const mod = !!(event && (event.metaKey || event.ctrlKey)) || modifierPressed;
      const delivery = followupDelivery(followupMode, mod);
      submitRunningFollowup(delivery, event);
      return true;
    }
    // 普通空闲提交（work / intake / chat idle）：统一记账、历史与草稿清理。
    void event;
    runLegacySubmitWithBookkeeping();
    return true;
  }

  function handleKeyDown(event) {
    const slashOpen = !!deps.isSlashMenuOpen();
    const historyList = historyEntries(deps.getPromptHistory());
    const action = zkComposerKeyAction(event, {
      composing,
      slashOpen,
      followupMode,
      historyIndex: zkHistoryIndex,
      historyAvailable: historyList.length > 0,
      text: ta.value,
    });
    if (action.type === "ime" || action.type === "newline" || action.type === "none") {
      // 菜单打开时 Enter 走 slash 分支，不要吞掉 IME 外的按键给全局。
      if (action.type === "delegate-slash") return false;
      return false;
    }
    if (action.type === "delegate-slash") return false;

    if (action.type === "history-reset") {
      event.preventDefault();
      setTextareaValue(zkDraftBeforeHistory, { fireInput: false });
      zkHistoryIndex = null;
      return true;
    }
    if (action.type === "history-up" || action.type === "history-down") {
      if (zkHistoryIndex === null) zkDraftBeforeHistory = ta.value;
      const res = stepPromptHistory({
        entries: historyList,
        index: zkHistoryIndex,
        direction: action.type === "history-up" ? "up" : "down",
        draft: zkDraftBeforeHistory,
      });
      if (!res.handled) return false;
      event.preventDefault();
      zkHistoryIndex = res.index;
      suppressNextHistoryReset = true;
      setTextareaValue(res.value, { fireInput: false });
      try { ta.selectionStart = ta.selectionEnd = ta.value.length; } catch { /* ignore */ }
      syncPrimaryButton();
      return true;
    }
    if (action.type === "submit") {
      const { mode } = currentModeInfo();
      if (mode === "gov") return false;
      if (mode === "chat" && deps.getRuntime().chatStreaming) {
        event.preventDefault();
        submitChatFollowupFromInput();
        return true;
      }
      if (mode === "running") {
        if (!ta.value.trim()) {
          // 运行中空输入按 Enter 不发送也不误停（与 ZCode submitDisabled 一致）。
          event.preventDefault();
          return true;
        }
        event.preventDefault();
        submitRunningFollowup(action.delivery, event);
        return true;
      }
      // 空闲 work / intake / chat：沿用 composerSubmit（内部走意图分流、治理门控、Chat 发送）
      event.preventDefault();
      runLegacySubmitWithBookkeeping();
      return true;
    }
    return false;
  }

  function onInput() {
    if (activeScopeKey !== scopeKeyNow()) syncDraftScope();
    if (!suppressNextHistoryReset) {
      if (zkHistoryIndex !== null) {
        const list = historyEntries(deps.getPromptHistory());
        if (ta.value !== list[zkHistoryIndex]) zkHistoryIndex = null;
      }
    }
    suppressNextHistoryReset = false;
    if (!composing) {
      lastTextByScope.set(scopeKeyNow(), ta.value);
      draftStore = putDraft(draftStore, scopeKeyNow(), ta.value, Date.now());
      scheduleDraftSave();
    }
    syncPrimaryButton();
    paintPlaceholder();
  }

  /* ---------------- 6. 状态胶囊行 ---------------- */
  function renderStatusExtras() {
    const { mode, rt } = currentModeInfo();
    const parts = [];
    if (mode === "running") {
      const guide = followupMode === "guide";
      parts.push(`<button type="button" class="zk-status-pill" data-zk-status-act="toggle-followup" title="切换运行中 Enter 默认行为（⌘Enter 执行另一种）">${ICONS.swap}<span>Enter：${guide ? "插话优先" : "排队"}</span></button>`);
      const plan = deps.getPlanProgress && deps.getPlanProgress();
      if (plan && Number.isFinite(plan.done) && Number.isFinite(plan.total) && plan.total > 0) {
        parts.push(`<span class="zk-status-pill zk-pill-static" title="当前运行计划进度"><span>计划</span><span class="zk-pill-sub">${esc(`${plan.done}/${plan.total}`)}</span></span>`);
      }
    } else if (mode === "chat" && rt.chatStreaming) {
      parts.push(`<button type="button" class="zk-status-pill is-live" data-zk-status-act="stop-chat" title="停止生成（⌘.）"><span class="zk-pulse-dot"></span><span>正在生成回复</span><span class="zk-pill-sub">停止</span></button>`);
    }
    const html = parts.join("");
    if (statusExtra.dataset.rendered !== html) {
      statusExtra.dataset.rendered = html;
      statusExtra.innerHTML = html;
    }
    const chipVisible = !!(runChip && !runChip.hidden && deps.getRuntime().sessionRunning);
    // #run-chip 由 app.js 控制 hidden；非运行会话时也强制确保不在 chat 态残留显示由 app.js 决定，不越权改。
    statusRow.hidden = !chipVisible && !html;
    return !statusRow.hidden;
  }

  /* ---------------- 7. 队列托盘与通知 ---------------- */
  let workQueueSlot = null;
  const slotObserver = new MutationObserver(() => syncDock());
  function adoptQueueSlot() {
    const found = doc.getElementById("queued-slot");
    if (found && found.parentElement !== dock) {
      dock.insertBefore(found, chatQueueEl);
    }
    const nextSlot = doc.getElementById("queued-slot");
    if (nextSlot !== workQueueSlot) {
      workQueueSlot = nextSlot;
      slotObserver.disconnect();
      if (workQueueSlot) slotObserver.observe(workQueueSlot, { childList: true, subtree: true });
    }
    return workQueueSlot;
  }

  function renderChatQueue() {
    const rt = deps.getRuntime();
    const queue = activeChatQueue(false);
    if (!rt.chatActive || !queue) {
      // 非对话语境隐藏本地队列托盘（内容保留在 Map 里，不丢失）。
      if (chatQueueEl.dataset.rendered !== "") {
        chatQueueEl.dataset.rendered = "";
        chatQueueEl.innerHTML = "";
      }
      chatQueueEl.hidden = true;
      return false;
    }
    const headModel = chatQueueHeaderModel(queue, { streaming: !!rt.chatStreaming });
    if (!headModel.visible) {
      if (chatQueueEl.dataset.rendered !== "") {
        chatQueueEl.dataset.rendered = "";
        chatQueueEl.innerHTML = "";
      }
      chatQueueEl.hidden = true;
      return false;
    }

    // 若输入框有用户正在编辑的草稿，自动发送暂缓（不把用户正在写的字发出去）。
    let hint = headModel.hint;
    if (!queue.paused && ta.value.trim()) hint = "输入框有草稿，发送或清空后自动继续队列";

    const collapsed = !!queue.collapsed;
    const editingId = String(queue.editingId || "");
    const detailId = String(queue.detailId || "");
    const headHtml = `<div class="q-head">
      <button type="button" class="q-toggle" data-zk-q="toggle" aria-expanded="${collapsed ? "false" : "true"}" aria-label="${collapsed ? "展开待发送队列" : "折叠待发送队列"}">${collapsed ? "⌄" : "⌃"}</button>
      <span class="q-head-title">${esc(headModel.title)}</span>
      <span class="zk-q-kind">对话排队</span>
      <span class="grow"></span>
      <span class="q-hint">${esc(collapsed ? "点击展开" : hint)}</span>
    </div>`;

    let body = "";
    if (!collapsed) {
      const banner = headModel.banner
        ? `<div class="zk-q-banner" role="status"><span class="zk-q-banner-text">${esc(headModel.banner)}</span><button type="button" class="zk-q-resume" data-zk-q="resume">${esc(headModel.resumeLabel)}</button></div>`
        : "";
      const rows = queue.items.map((item, index) => {
        const pos = index + 1;
        const id = String(item.id);
        const dataAttrs = `data-qid="${esc(id)}" data-zkid="${esc(id)}"`;
        if (id === editingId) {
          return `<div class="q-item editing zk-q-item" ${dataAttrs}>
            <span class="q-index" aria-label="第 ${pos} 条">${pos}</span>
            <input class="q-edit zk-q-edit" data-zk-q-edit="${esc(id)}" value="${esc(item.text)}" maxlength="600" spellcheck="false" aria-label="编辑第 ${pos} 条待发送消息">
            <div class="q-acts">
              <button type="button" class="q-act" data-zk-q="save" data-qid="${esc(id)}" title="保存 (↵)" aria-label="保存">✓</button>
              <button type="button" class="q-act" data-zk-q="cancel" title="取消 (Esc)" aria-label="取消">×</button>
            </div>
          </div>`;
        }
        const detail = id === detailId
          ? `<div class="q-detail-pop" role="dialog" aria-label="第 ${pos} 条排队消息详情">
              <div class="q-detail-head"><span>第 ${pos} 条 · 完整内容</span><span class="grow"></span><button type="button" class="q-act" data-zk-q="close-detail" aria-label="关闭详情">×</button></div>
              <div class="q-detail-text">${esc(item.text || "")}</div>
            </div>` : "";
        const attLine = item.attachments && item.attachments.length
          ? `<div class="zk-q-atts">${ICONS.clip}<span>${esc(item.attachments.map(a => a.name).join("、"))}</span></div>` : "";
        const stateText = item.id === queue.inFlightId
          ? "正在发送…"
          : queue.paused
            ? "已暂停 · 内容已保留"
            : (rt.chatStreaming ? "排队中 · 本轮回复结束后发送" : "排队中 · 即将自动发送");
        return `<div class="q-item zk-q-item${queue.paused ? " paused" : " queued"}${detail ? " detail-open" : ""}" ${dataAttrs} data-zk-chat-row="${esc(id)}" tabindex="0">
          <span class="q-position"><span class="q-index" aria-label="第 ${pos} 条">${pos}</span></span>
          <div class="q-main">
            <button type="button" class="q-text" data-zk-q="detail" data-qid="${esc(id)}" title="查看完整内容">${esc(item.text || item.attachments.map(a => a.name).join("、"))}</button>
            ${attLine}
            <div class="q-state">${esc(stateText)}</div>
          </div>
          <div class="q-acts">
            ${index > 0 ? `<button type="button" class="q-act" data-zk-q="up" data-qid="${esc(id)}" title="上移 (Alt+↑)" aria-label="上移">↑</button>` : ""}
            ${index < queue.items.length - 1 ? `<button type="button" class="q-act" data-zk-q="down" data-qid="${esc(id)}" title="下移 (Alt+↓)" aria-label="下移">↓</button>` : ""}
            <button type="button" class="q-act" data-zk-q="refill" data-qid="${esc(id)}" title="回填输入框" aria-label="回填输入框">↩</button>
            <button type="button" class="q-act" data-zk-q="edit" data-qid="${esc(id)}" title="编辑" aria-label="编辑">✎</button>
            <button type="button" class="q-act danger" data-zk-q="remove" data-qid="${esc(id)}" title="删除" aria-label="删除">×</button>
          </div>
          ${detail}
        </div>`;
      }).join("");
      body = banner + `<div class="q-list">${rows}</div>`;
    }
    const html = `<div class="queued-msgs zk-queued-msgs${collapsed ? " collapsed" : ""}" data-queue-panel aria-label="对话待发送队列">${headHtml}${body}</div>`;
    chatQueueEl.hidden = false;
    if (chatQueueEl.dataset.rendered !== html) {
      chatQueueEl.dataset.rendered = html;
      chatQueueEl.innerHTML = html;
      const editingInput = editingId ? chatQueueEl.querySelector(".zk-q-edit") : null;
      if (editingInput && doc.activeElement !== editingInput) {
        editingInput.focus({ preventScroll: true });
        try { editingInput.selectionStart = editingInput.selectionEnd = editingInput.value.length; } catch { /* ignore */ }
      }
    }
    return true;
  }

  chatQueueEl.addEventListener("click", event => {
    const btn = event.target.closest("[data-zk-q]");
    if (!btn) return;
    event.preventDefault();
    event.stopPropagation();
    const act = btn.dataset.zkQ;
    const queue = activeChatQueue(true);
    const id = btn.dataset.qid || "";
    if (act === "toggle") {
      queue.collapsed = !queue.collapsed;
      if (queue.collapsed) queue.detailId = null;
      renderChatQueue();
      return;
    }
    if (act === "resume") {
      queue.paused = false;
      queue.pauseReason = "";
      queue.inFlightId = null;
      renderChatQueue();
      tickChatQueue(true);
      return;
    }
    if (act === "cancel") {
      queue.editingId = null;
      renderChatQueue();
      return;
    }
    const index = queue.items.findIndex(m => m.id === id);
    if (index < 0) return;
    const item = queue.items[index];
    if (act === "edit") {
      queue.editingId = id;
      queue.detailId = null;
      renderChatQueue();
    } else if (act === "save") {
      commitChatQueueEdit(queue, id);
    } else if (act === "remove") {
      queue.items.splice(index, 1);
      if (queue.items.length === 0) { queue.paused = false; queue.pauseReason = ""; }
      renderChatQueue();
      syncAll();
    } else if (act === "up" || act === "down") {
      const res = queueMove(queue.items, id, act === "up" ? -1 : 1);
      if (res.moved) {
        queue.items = res.list;
        renderChatQueue();
      }
    } else if (act === "refill") {
      queue.items.splice(index, 1);
      const merged = ta.value.trim() ? `${ta.value.replace(/\s+$/, "")}\n${item.text}` : item.text;
      setTextareaValue(merged, { fireInput: false });
      if (item.attachments && item.attachments.length) {
        const current = deps.getChatAttachments();
        const nextAtt = current.concat(item.attachments.map(a => ({ ...a }))).slice(0, 3);
        deps.setChatAttachments(nextAtt);
        deps.renderChatAttachments();
      }
      onInput();
      ta.focus({ preventScroll: true });
      renderChatQueue();
    } else if (act === "detail") {
      queue.detailId = queue.detailId === id ? null : id;
      renderChatQueue();
    } else if (act === "close-detail") {
      queue.detailId = null;
      renderChatQueue();
    }
  });

  function commitChatQueueEdit(queue, id) {
    const input = Array.from(chatQueueEl.querySelectorAll(".zk-q-edit"))
      .find(el => el.getAttribute("data-zk-q-edit") === id);
    const item = queue.items.find(m => m.id === id);
    if (input && item) {
      const v = input.value.trim();
      if (!v) return; // 空编辑不静默丢消息，保留原内容直到用户取消或删除
      item.text = v;
    }
    queue.editingId = null;
    renderChatQueue();
  }

  chatQueueEl.addEventListener("keydown", event => {
    const input = event.target.closest(".zk-q-edit");
    if (input) {
      if (event.key === "Enter" && !isComposingEvent(event)) {
        event.preventDefault();
        event.stopPropagation();
        commitChatQueueEdit(activeChatQueue(true), input.getAttribute("data-zk-q-edit"));
      } else if (event.key === "Escape") {
        event.preventDefault();
        event.stopPropagation();
        activeChatQueue(true).editingId = null;
        renderChatQueue();
      }
      return;
    }
    const row = event.target.closest("[data-zk-chat-row]");
    if (row && event.altKey && (event.key === "ArrowUp" || event.key === "ArrowDown")) {
      event.preventDefault();
      event.stopPropagation();
      const queue = activeChatQueue(true);
      const id = row.getAttribute("data-zk-chat-row");
      const res = queueMove(queue.items, id, event.key === "ArrowUp" ? -1 : 1);
      if (res.moved) {
        queue.items = res.list;
        renderChatQueue();
        const nextRow = chatQueueEl.querySelector(`[data-zk-chat-row="${CSS.escape(id)}"]`);
        if (nextRow) nextRow.focus({ preventScroll: true });
      }
    }
  });

  function isComposingEvent(e) { return e.isComposing || e.keyCode === 229 || composing; }

  /* 对话本地队列自动发送状态机：仅在用户正查看该线程、输入框无草稿、未暂停、未在流式时触发。 */
  function tickChatQueue(force = false) {
    const rt = deps.getRuntime();
    if (!rt.chatActive) return;
    const queue = activeChatQueue(false);
    if (!queue || !queue.items.length) return;
    if (queue.paused) {
      if (queue.inFlightId) queue.inFlightId = null;
      return;
    }
    if (queue.inFlightId) {
      const item = queue.items.find(m => m.id === queue.inFlightId);
      if (!item) { queue.inFlightId = null; renderChatQueue(); return; }
      const lastUser = (rt.chatLastUserText || "");
      const confirmed = !!rt.chatStreaming || (lastUser === item.text && (Date.now() - queue.inFlightSince) < 15000);
      if (confirmed) {
        queue.items = queue.items.filter(m => m.id !== queue.inFlightId);
        queue.inFlightId = null;
        queue.inFlightSince = 0;
        queue.lastDrainAt = Date.now();
        if (activeScopeKey) {
          draftStore = dropDraft(draftStore, activeScopeKey);
          persistDraftNow();
        }
        renderChatQueue();
        syncPrimaryButton();
        return;
      }
      if (Date.now() - queue.inFlightSince > 6000) {
        // 发送未能启动流：保留原条目在队列首位（从未删除），暂停并给出恢复入口。
        queue.inFlightId = null;
        queue.paused = true;
        queue.pauseReason = CHAT_QUEUE_PAUSE_REASONS.error;
        renderChatQueue();
        deps.toast("排队消息未能发出，已保留在队列中");
      }
      return;
    }
    if (queue.collapsed && !force) { /* collapsed 只影响显示，不阻止发送 */ }
    if (rt.chatStreaming || deps.isChatStreamActive()) return;
    if (!(deps.getHealth() && deps.getHealth().live)) return;
    // 用户正在输入新草稿时不抢输入框，也不覆盖未发出的字。
    if (ta.value.trim() || deps.getChatAttachments().length) return;
    if (!force && Date.now() - (queue.lastDrainAt || 0) < 900) return;

    const item = queue.items[0];
    queue.inFlightId = item.id;
    queue.inFlightSince = Date.now();
    queue.lastDrainAt = Date.now();
    setTextareaValue(item.text, { fireInput: false });
    deps.setChatAttachments(item.attachments.map(a => ({ ...a })));
    deps.renderChatAttachments();
    renderChatQueue();
    try {
      Promise.resolve(deps.sendChatFromComposer()).catch(() => {});
    } catch {
      queue.inFlightId = null;
      queue.paused = true;
      queue.pauseReason = CHAT_QUEUE_PAUSE_REASONS.error;
      renderChatQueue();
    }
  }

  /* ---------------- 8. Work 队列事件统一委托（修复启动时 queueSlot=null 失效） ---------------- */
  dock.addEventListener("click", event => {
    const statusAct = event.target.closest("[data-zk-status-act]");
    if (statusAct) {
      event.preventDefault();
      event.stopPropagation();
      if (statusAct.dataset.zkStatusAct === "toggle-followup") {
        followupMode = followupMode === "guide" ? "queue" : "guide";
        writeStorage(FOLLOWUP_STORAGE_KEY, followupMode);
        deps.toast(followupMode === "guide"
          ? "运行中 Enter 已设为「插话优先」，⌘Enter 改为排队"
          : "运行中 Enter 已设为「排队」，⌘Enter 改为插话优先");
        paintPlaceholder();
        syncAll();
      } else if (statusAct.dataset.zkStatusAct === "stop-chat") {
        markManualChatPause();
        deps.stopChat();
        syncAll();
      }
      return;
    }
    // Work 队列按钮（#queued-slot 已移入 dock，不再位于 #main 内，由这里委托给 app.js 的 handleQueueAction）
    const qBtn = event.target.closest("#queued-slot [data-q-act]");
    if (qBtn) {
      event.preventDefault();
      event.stopPropagation();
      if (qBtn.dataset.qAct !== "drag") {
        deps.onWorkQueueAction(qBtn);
        queueMicrotask(() => syncDock());
      }
    }
  });

  dock.addEventListener("keydown", event => {
    const edit = event.target.closest("#queued-slot .q-edit");
    if (edit) {
      if (event.key === "Enter" && !isComposingEvent(event)) {
        event.preventDefault();
        event.stopPropagation();
        const item = edit.closest("[data-mid]");
        item?.querySelector('[data-q-act="save"]')?.click();
      } else if (event.key === "Escape") {
        event.preventDefault();
        event.stopPropagation();
        const item = edit.closest("[data-mid]");
        item?.querySelector('[data-q-act="cancel"]')?.click();
      }
      return;
    }
    const row = event.target.closest("#queued-slot .q-item[data-mid]");
    if (row && event.altKey && (event.key === "ArrowUp" || event.key === "ArrowDown")) {
      event.preventDefault();
      event.stopPropagation();
      const sel = event.key === "ArrowUp" ? '[data-q-act="moveup"]' : '[data-q-act="movedown"]';
      row.querySelector(sel)?.click();
    }
  });

  // Work 队列拖拽调序（对齐 app.js 原逻辑，但挂在常驻 dock 上不再丢失监听）
  let dragMid = null;
  function clearDragMarks() {
    dock.querySelectorAll(".q-item.dragging, .q-item.drop-before, .q-item.drop-after")
      .forEach(el => el.classList.remove("dragging", "drop-before", "drop-after"));
  }
  dock.addEventListener("dragstart", event => {
    const item = event.target.closest("#queued-slot .q-item[draggable='true']");
    if (!item || !event.dataTransfer) return;
    dragMid = item.getAttribute("data-mid") || null;
    if (!dragMid) return;
    event.dataTransfer.effectAllowed = "move";
    try { event.dataTransfer.setData("text/plain", dragMid); } catch { /* ignore */ }
    item.classList.add("dragging");
  });
  dock.addEventListener("dragover", event => {
    if (!dragMid) return;
    const item = event.target.closest("#queued-slot .q-item[data-mid]");
    if (!item) return;
    event.preventDefault();
    if (event.dataTransfer) event.dataTransfer.dropEffect = "move";
    clearDragMarks();
    const rect = item.getBoundingClientRect();
    item.classList.add(event.clientY > rect.top + rect.height / 2 ? "drop-after" : "drop-before");
  });
  dock.addEventListener("drop", event => {
    if (!dragMid) return;
    event.preventDefault();
    event.stopPropagation();
    const draggedId = dragMid;
    const item = event.target.closest("#queued-slot .q-item[data-mid]");
    const rect = item ? item.getBoundingClientRect() : null;
    const after = !!(rect && event.clientY > rect.top + rect.height / 2);
    const targetId = item ? item.getAttribute("data-mid") : null;
    dragMid = null;
    clearDragMarks();
    if (targetId) deps.reorderWorkQueueToId(draggedId, targetId, after, computeDropIndex);
  });
  dock.addEventListener("dragend", () => { dragMid = null; clearDragMarks(); });

  function renderWorkQueueNotice() {
    const s = deps.getActiveWorkSession();
    if (!s || s.running || !Array.isArray(s.queuedMsgs)) {
      workNoticeEl.hidden = true;
      workNoticeEl.innerHTML = "";
      return false;
    }
    const drafts = s.queuedMsgs.filter(m => m.state === "draft" || m.state === "failed");
    if (!drafts.length) {
      workNoticeEl.hidden = true;
      workNoticeEl.innerHTML = "";
      return false;
    }
    const html = `<span class="zk-notice-dot"></span><span>运行已结束，${drafts.length} 条未送达消息保留为草稿 · 点「↩」回填输入框后可重新发送</span>`;
    if (workNoticeEl.innerHTML !== html) workNoticeEl.innerHTML = html;
    workNoticeEl.hidden = false;
    return true;
  }

  function syncDock() {
    if (!workQueueSlot || !workQueueSlot.isConnected || workQueueSlot.parentElement !== dock) adoptQueueSlot();
    const chatVisible = renderChatQueue();
    const noticeVisible = renderWorkQueueNotice();
    const statusVisible = renderStatusExtras();
    const workQueueVisible = !!(workQueueSlot && workQueueSlot.innerHTML.trim());
    const anyVisible = chatVisible || noticeVisible || statusVisible || workQueueVisible;
    if (dock.hidden === anyVisible) dock.hidden = !anyVisible;
  }

  /* ---------------- 9. 「+」菜单：ZCode 底部快捷键图例 + ↑↓ 循环键盘 ---------------- */
  function decorateAddMenu() {
    if (!addMenu || addMenu.hidden) return;
    if (addMenu.querySelector(".zk-add-menu-foot")) return;
    const mode = currentModeInfo().mode;
    const hints = mode === "work" || mode === "intake"
      ? [["@", "添加上下文"], ["/", "选择能力"]]
      : [["/", "选择命令"]];
    const foot = doc.createElement("div");
    foot.className = "zk-add-menu-foot";
    foot.innerHTML = hints.map(([k, label]) =>
      `<span class="zk-add-hint"><code class="zk-code">${k}</code><span>${label}</span></span>`).join("")
      + `<span class="zk-add-foot-tip">↑↓ 选择 · ↵ 确认</span>`;
    addMenu.appendChild(foot);
  }
  if (addMenu) {
    const addMenuObserver = new MutationObserver(() => decorateAddMenu());
    addMenuObserver.observe(addMenu, { childList: true, attributes: true, attributeFilter: ["hidden"] });
    addMenu.addEventListener("keydown", event => {
      if (!["ArrowDown", "ArrowUp", "Enter", "Tab"].includes(event.key)) return;
      // Escape 已有 app.js 处理器关闭并回焦 #composer-open；这里只处理循环移动与选择。
      const items = Array.from(addMenu.querySelectorAll("button:not([disabled])"))
        .filter(el => el.offsetParent !== null || el.getClientRects().length > 0);
      if (!items.length) return;
      if (event.key === "ArrowDown" || event.key === "ArrowUp") {
        event.preventDefault();
        event.stopPropagation();
        const cur = items.indexOf(doc.activeElement);
        const next = cur < 0
          ? (event.key === "ArrowDown" ? 0 : items.length - 1)
          : (cur + (event.key === "ArrowDown" ? 1 : -1) + items.length) % items.length;
        items[next].focus({ preventScroll: true });
      } else if (event.key === "Enter" && doc.activeElement && items.includes(doc.activeElement)) {
        event.preventDefault();
        doc.activeElement.click();
      }
    });
  }

  /* ---------------- 10. 上下文容量弹层（ZCode contextUsage） ---------------- */
  let ctxPopoverOpen = false;
  function closeCtxPopover() {
    if (!ctxPopoverOpen) return;
    ctxPopoverOpen = false;
    ctxPopover.hidden = true;
    if (ctxRing) ctxRing.setAttribute("aria-expanded", "false");
  }
  function openCtxPopover() {
    const info = deps.getContextUsage();
    if (!info) return;
    const pct = Math.max(0, Math.min(100, info.pct));
    const fmt = n => Number(n || 0).toLocaleString("zh-CN");
    ctxPopover.innerHTML = `<div class="zk-ctx-head"><span>上下文容量</span><span class="zk-ctx-pct-num">${pct}%</span></div>
      <div class="zk-ctx-track" aria-hidden="true"><div class="zk-ctx-fill${pct >= 85 ? " is-danger" : pct >= 60 ? " is-warn" : ""}" style="width:${pct}%"></div></div>
      <div class="zk-ctx-meta"><span>已用 ${esc(fmt(info.used))} / ${esc(fmt(info.max))} tokens</span></div>
      <div class="zk-ctx-desc">提示词、工具调用和回复都会共享上下文窗口。容量接近上限时系统会按预算约束截断。</div>`;
    ctxPopover.hidden = false;
    ctxPopoverOpen = true;
    if (ctxRing) ctxRing.setAttribute("aria-expanded", "true");
  }
  if (ctxRing) {
    ctxRing.addEventListener("click", event => {
      event.preventDefault();
      event.stopPropagation();
      if (ctxPopoverOpen) closeCtxPopover();
      else openCtxPopover();
    });
    ctxRing.addEventListener("keydown", event => {
      if (event.key === "Enter" || event.key === " ") {
        event.preventDefault();
        if (ctxPopoverOpen) closeCtxPopover();
        else openCtxPopover();
      }
    });
  }

  /* ---------------- 11. 剪贴板与拖拽附件 ---------------- */
  async function addTextFilesToChat(fileList) {
    const files = Array.from(fileList || []);
    const attachments = deps.getChatAttachments().slice();
    let added = 0;
    for (const file of files) {
      if (attachments.length >= 3) { deps.toast("最多 3 个附件"); break; }
      if (file.size > 64 * 1024) { deps.toast(`${file.name} 超过 64 KiB`); continue; }
      let text;
      try { text = await file.text(); } catch { deps.toast(`${file.name} 读取失败`); continue; }
      if (text.includes("\u0000")) { deps.toast(`${file.name} 不是纯文本文件`); continue; }
      attachments.push({ name: file.name, text });
      added += 1;
    }
    if (added) {
      deps.setChatAttachments(attachments);
      deps.renderChatAttachments();
      syncPrimaryButton();
    }
  }

  ta.addEventListener("paste", event => {
    const cd = event.clipboardData;
    if (!cd) return;
    const text = cd.getData("text/plain") || "";
    const html = cd.getData("text/html") || "";
    if (isTabularClipboard(text, html)) return; // 表格文本直接插入
    const rt = deps.getRuntime();
    if (!rt.chatActive) return; // Work 文本粘贴保持原样
    const files = cd.files && cd.files.length ? Array.from(cd.files) : [];
    if (files.length) {
      event.preventDefault();
      event.stopPropagation();
      addTextFilesToChat(files);
      return;
    }
    // ZCode ytn：>= 15 KiB 长文本转 .txt 附件，避免把几万字塞进 textarea。
    if (isLargePasteText(text) && deps.getChatAttachments().length < 3) {
      event.preventDefault();
      event.stopPropagation();
      deps.setChatAttachments(deps.getChatAttachments().concat({
        name: pastedTextFileName(new Date()),
        text,
      }));
      deps.renderChatAttachments();
      deps.toast("长文本已转为文本附件（≥15 KiB），发送时一并提交");
      syncPrimaryButton();
    }
  });

  let dragDepth = 0;
  function canDropExternalHere() {
    // 仅对话态支持外部文件附件；其它态拦截 drop 防止全局 fromFile 把文件当 trace JSON 解析而冲掉主区。
    return deps.getRuntime().chatActive;
  }
  function setDropOverlay(visible, labelText) {
    dropOverlay.hidden = !visible;
    if (visible && labelText) {
      const labelEl = doc.getElementById("zk-drop-label");
      if (labelEl) labelEl.textContent = labelText;
    }
  }
  box.addEventListener("dragenter", event => {
    if (!hasExternalFilesInDrag(event.dataTransfer && event.dataTransfer.types)) return;
    event.preventDefault();
    dragDepth += 1;
    if (canDropExternalHere()) setDropOverlay(true, "松开以添加附件");
  });
  box.addEventListener("dragover", event => {
    if (!hasExternalFilesInDrag(event.dataTransfer && event.dataTransfer.types)) return;
    event.preventDefault();
    event.stopPropagation();
    if (event.dataTransfer) event.dataTransfer.dropEffect = canDropExternalHere() ? "copy" : "none";
  });
  box.addEventListener("dragleave", event => {
    if (!hasExternalFilesInDrag(event.dataTransfer && event.dataTransfer.types)) return;
    dragDepth = Math.max(0, dragDepth - 1);
    if (dragDepth === 0) setDropOverlay(false);
  });
  box.addEventListener("drop", event => {
    if (!hasExternalFilesInDrag(event.dataTransfer && event.dataTransfer.types)) return;
    event.preventDefault();
    event.stopPropagation();
    dragDepth = 0;
    setDropOverlay(false);
    const files = event.dataTransfer.files;
    if (canDropExternalHere() && files && files.length) {
      addTextFilesToChat(files);
    } else {
      deps.toast("文本附件请在「对话」中拖入；工作区文件可在输入框用 @ 引用");
    }
  });

  /* ---------------- 12. 文档级监听：修饰键、Esc/外部点击关弹层、⌘. 停止标记 ---------------- */
  doc.addEventListener("click", event => {
    if (!ctxPopoverOpen) return;
    if (ctxPopover.contains(event.target) || (ctxRing && ctxRing.contains(event.target))) return;
    closeCtxPopover();
  });
  doc.addEventListener("keydown", event => {
    if (event.metaKey || event.ctrlKey) {
      if (!modifierPressed) {
        modifierPressed = true;
        if (currentModeInfo().mode === "running") syncPrimaryButton();
      }
    }
    // 「+」菜单：旧 toggle 不会把焦点移进菜单。焦点还在触发按钮上时，↑↓ 直接把焦点
    // 送进/送进末项（之后由菜单自身 keydown 循环）；菜单内 Esc 关闭后把焦点还给「+」。
    if (addMenu && !addMenu.hidden) {
      const focused = doc.activeElement;
      const inMenu = !!(focused && addMenu.contains(focused));
      const onPlus = !!(focused && focused.id === "composer-open");
      if ((event.key === "ArrowDown" || event.key === "ArrowUp") && onPlus) {
        const items = Array.from(addMenu.querySelectorAll("button:not([disabled])"))
          .filter(el => el.offsetParent !== null || el.getClientRects().length > 0);
        if (items.length) {
          event.preventDefault();
          event.stopPropagation();
          items[event.key === "ArrowDown" ? 0 : items.length - 1].focus({ preventScroll: true });
        }
      } else if (event.key === "Escape" && inMenu) {
        // 交给 app.js 的 Esc 关闭菜单；关闭后归还焦点（ZCode 关闭焦点归还语义）。
        setTimeout(() => {
          const menuNow = doc.getElementById("composer-add-menu");
          if (menuNow && menuNow.hidden) {
            const plusBtn = doc.getElementById("composer-open");
            if (plusBtn) plusBtn.focus({ preventScroll: true });
          }
        }, 0);
      }
    }
    if (event.key === "Escape" && ctxPopoverOpen) {
      closeCtxPopover();
      ta.focus({ preventScroll: true });
      event.stopPropagation();
    }
    if ((event.metaKey || event.ctrlKey) && event.key === ".") {
      const rt = deps.getRuntime();
      if (rt.chatActive && rt.chatStreaming) markManualChatPause();
    }
  }, true);
  const clearMod = () => {
    if (modifierPressed) {
      modifierPressed = false;
      if (currentModeInfo().mode === "running") syncPrimaryButton();
    }
  };
  win.addEventListener("keyup", clearMod, true);
  win.addEventListener("blur", () => { clearMod(); flushDraftNow(); });
  win.addEventListener("pagehide", flushDraftNow);
  ta.addEventListener("focusin", () => { syncDraftScope(); });
  ta.addEventListener("blur", () => {
    flushDraftNow();
  });
  ta.addEventListener("compositionstart", () => { composing = true; });
  ta.addEventListener("compositionend", () => { composing = false; onInput(); });

  // 监听 #main 重渲染自动收编新渲染出的 #queued-slot；监听其内容变化更新 dock 显隐。
  let adoptScheduled = false;
  const scheduleAdopt = () => {
    if (adoptScheduled) return;
    adoptScheduled = true;
    requestAnimationFrame(() => {
      adoptScheduled = false;
      adoptQueueSlot();
      syncDock();
      syncPrimaryButton();
      paintPlaceholder();
    });
  };
  if (mainEl) {
    const mainObserver = new MutationObserver(scheduleAdopt);
    mainObserver.observe(mainEl, { childList: true, subtree: true });
  }
  adoptQueueSlot();

  function syncAll() {
    syncDraftScope();
    syncPrimaryButton();
    paintPlaceholder();
    syncDock();
  }

  // 轻量兜底同步：状态签名未变时不写 DOM，成本极低，保证异步 SSE / chat-ui 重绘后 ZCode 状态始终一致。
  let tickCount = 0;
  setInterval(() => {
    tickCount += 1;
    applyPendingInitialDraft();
    if (activeScopeKey !== scopeKeyNow()) syncDraftScope();
    syncPrimaryButton();
    paintPlaceholder();
    syncDock();
    tickChatQueue();
  }, 280);

  syncAll();

  return {
    handlePrimaryClick,
    handleKeyDown,
    onInput,
    sync: syncAll,
    isComposing: () => composing,
    getFollowupMode: () => followupMode,
    // 便于 E2E / 调试检查内部真实状态（只读快照）
    debugState: () => ({
      scope: scopeKeyNow(),
      followupMode,
      historyIndex: zkHistoryIndex,
      chatQueue: (activeChatQueue(false) || {}).items || [],
      draftScopes: Object.keys(draftStore),
    }),
  };
}
