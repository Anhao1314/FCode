"use strict";

import { applyChatEvent, createChatStreamRegistry } from "../core/chat-streams.js";
import { chatVisibleText } from "../core/chat-format.js";
import { messageDisplayLimit } from "../core/render-budget.js";
import { patchChatLiveMessage } from "../core/chat-live.js";
import { reconcileChat, invalidateChatMessage } from "../core/chat-reconcile.js";

/* /audit <target> 斜杠命令:在唯一对话框里触发审计管线。
   解析是纯函数,node --test 直接覆盖;执行走 POST /api/audit/run,
   轮询 /api/audit/jobs/<id>,完成后给统一壳内的审计面深链(#/audit/<dir>)。 */
export function parseAuditCommand(text) {
  const match = /^\s*\/audit\s+(\S[\s\S]*)$/.exec(text || "");
  return match ? match[1].trim() : null;
}

export function auditStatusText(job) {
  if (!job) return "审计任务不存在";
  if (job.status === "running") return `⏳ 审计进行中(job ${job.job_id})…完成后在审计台查看发现`;
  if (job.status === "done") {
    const target = job.audit_id ? `/#/audit/${encodeURIComponent(job.audit_id)}` : "/#/audit";
    return `✅ 审计完成:${job.findings} 条发现、${job.evidence ?? "—"} 条证据。发现账本:[打开审计台](${target})`;
  }
  if (job.status === "failed") return `❌ 审计失败:${job.error || "unknown"}`;
  return `审计状态:${job.status}`;
}

/* 对话线程、消息流与模式切换。运行镜像和 Provider 设置分别在独立模块。 */
export function createChatUI(deps) {
  const d = deps;
  const { chat, chatModelChoice } = d;
  const streams = createChatStreamRegistry();
  let openChatSeq = 0;
  let mountedChatThread = null;
  const HISTORY_PAGE_SIZE = 60;
  let historyStart = 0;
  let firstVisibleId = null;
  let pendingSeq = 0;
  // 侧栏分页状态：baselineVersion 只在 reset 开始/结束时推进；append 必须
  // 绑定发起时的基线版本。serverRows 只统计已接受的服务端行，不含
  // mergeLiveThreads() 插入的本地占位行。
  let resetSeq = 0;
  let resetInFlight = 0;
  let baselineVersion = 0;
  let serverRows = 0;
  let serverIds = new Set();
  let appendInFlight = null;
  // 归档成功的线程不再允许 mergeLiveThreads 把仍在流式的占位行带回侧栏。
  const archivedIds = new Set();

  // 同一线程可能连续多轮：optimistic 消息 id 必须唯一，否则停止后立刻
  // 发下一条时两个 pending-assistant 会争同一个 DOM 节点。
  const pendingId = prefix => `${prefix}-${Date.now()}-${++pendingSeq}`;

  const streamFor = thread => streams.get(thread);
  // “可见”必须同时要求对话视图仍在前台：切到 Work 时 chat.current 可能
  // 仍保留（便于切回），但后台流不得改标题或消息 DOM。
  const visible = thread => chat.active && !!thread && chat.current === thread;

  /* 本地正在流式更新的线程不能被旧的服务端列表快照回滚：保留本地标题，
     服务端还没列出时先补一行，流结束后再以服务端事实为准。 */
  function mergeLiveThreads(list) {
    for (const entry of streams.entries()) {
      const thread = entry.thread;
      if (!thread || !thread.id || archivedIds.has(thread.id)) continue;
      const index = list.findIndex(item => item.id === thread.id);
      if (index < 0) {
        list.unshift({
          id: thread.id,
          title: thread.title || "新对话",
          updated_at: new Date().toISOString(),
        });
      } else if (thread.title && list[index].title !== thread.title) {
        list[index] = { ...list[index], title: thread.title };
      }
    }
    return list;
  }

  function commitThreadList(next, total) {
    if (Number.isFinite(Number(total))) chat.total = Number(total);
    d.setChatThreads(next);
    chat.threads = next;
    renderChats();
  }

  async function fetchThreadPage(offset) {
    const response = await fetch(
      `/api/chat/threads?limit=${chat.limit}&offset=${offset}`,
      { cache: "no-store" },
    );
    if (!response.ok) throw new Error(`HTTP ${response.status}`);
    const data = await response.json();
    if (!data || !Array.isArray(data.threads)) throw new Error("对话列表响应格式不正确");
    return data;
  }

  async function loadChatThreads(reset = true) {
    const health = d.getHealth();
    if (!health || !health.live) return { skipped: true };

    if (reset) {
      const requestId = ++resetSeq;
      resetInFlight = requestId;
      // reset 开始即结束旧基线：此前发出的 append 都不能再写。成功或失败
      // 收尾时再推进一次，让 reset 期间启动的 append 同样失效。
      baselineVersion += 1;
      try {
        const data = await fetchThreadPage(0);
        if (requestId !== resetSeq) return { stale: true };
        baselineVersion += 1;
        resetInFlight = 0;
        serverRows = data.threads.length;
        serverIds = new Set(data.threads.filter(thread => thread && thread.id).map(thread => thread.id));
        const next = mergeLiveThreads(data.threads.filter(thread => thread && !archivedIds.has(thread.id)));
        commitThreadList(next, data.total);
        return { applied: true, total: chat.total, serverRows };
      } catch (error) {
        if (requestId !== resetSeq) return { stale: true, error };
        baselineVersion += 1;
        resetInFlight = 0;
        return { applied: false, error };
      }
    }

    if (appendInFlight) return { skipped: true, reason: "append-in-flight" };
    const token = { version: baselineVersion, offset: serverRows };
    appendInFlight = token;
    try {
      const data = await fetchThreadPage(token.offset);
      // 响应前后都校验基线；reset 在途时也不接受任何 append。
      if (token !== appendInFlight || token.version !== baselineVersion || resetInFlight) {
        return { stale: true, offset: token.offset };
      }
      const current = d.getChatThreads();
      const known = new Set(current.map(thread => thread.id));
      const page = data.threads.filter(thread => thread && thread.id && !archivedIds.has(thread.id));
      const additions = page.filter(thread => !known.has(thread.id));
      serverRows += data.threads.length;
      for (const thread of page) serverIds.add(thread.id);
      const next = mergeLiveThreads(current.concat(additions));
      commitThreadList(next, data.total);
      return { applied: true, offset: token.offset, serverRows };
    } catch (error) {
      if (token !== appendInFlight || token.version !== baselineVersion || resetInFlight) {
        return { stale: true, offset: token.offset, error };
      }
      return { applied: false, offset: token.offset, error };
    } finally {
      if (appendInFlight === token) appendInFlight = null;
    }
  }

  function renderChats() {
    const nav = document.getElementById("chat-nav");
    if (!nav) return;
    const threads = d.getChatThreads();
    const head = document.getElementById("chat-chats");
    if (head) head.innerHTML = d.chatSectionHtml(threads.length);
    const list = threads.filter(thread => !d.isChatPinned(thread.id));
    // 只把服务端未加载行算作“还有 N 条”：本地流式占位不参与，
    // pinned 行已包含在 serverRows 里。
    const remaining = Math.max(0, (Number(chat.total) || 0) - serverRows);
    nav.innerHTML = d.chatRowsHtml(list, {
      activeId: chat.current ? chat.current.id : null,
      total: chat.total,
      remaining,
      pinnedOf: d.isChatPinned,
    });
  }

  function handleChatDelete(threadId, el) {
    if (chat.deleteArmed !== threadId) {
      chat.deleteArmed = threadId;
      el.textContent = "确认";
      el.classList.add("armed");
      clearTimeout(chat.deleteTimer);
      chat.deleteTimer = setTimeout(() => {
        chat.deleteArmed = null;
        chat.deleteTimer = null;
        renderChats();
      }, 3000);
      return;
    }
    chat.deleteArmed = null;
    clearTimeout(chat.deleteTimer);
    (async () => {
      try {
        const response = await fetch(`/api/chat/threads/${encodeURIComponent(threadId)}`, { method: "DELETE" });
        const data = await response.json().catch(() => ({}));
        if (!response.ok) throw new Error(data.error || `HTTP ${response.status}`);
        // 只有真正计入过 serverRows 的服务端行才扣减分页位置；纯本地
        // 流式占位不在服务端列表里，扣减会让下一页跳过真实记录。
        const loadedFromServer = serverIds.delete(threadId);
        if (loadedFromServer) {
          serverRows = Math.max(0, serverRows - 1);
          chat.total = Math.max(0, chat.total - 1);
        }
        if (threadId) archivedIds.add(threadId);
        // 归档改变了服务端列表：在途 reset/append 的基线全部失效，避免
        // 旧响应把刚归档的线程重新带回。
        baselineVersion += 1;
        resetSeq += 1;
        resetInFlight = 0;
        appendInFlight = null;
        const next = d.getChatThreads().filter(thread => thread.id !== threadId);
        d.setChatThreads(next);
        chat.threads = next;
        if (chat.current && chat.current.id === threadId) newChat();
        renderChats();
        d.toast("对话已从列表移除（事件链保留）");
      } catch (error) { d.toast("删除失败：" + error.message); }
    })();
  }

  /* 离开视图只清理“投影”（绘制定时器与 DOM 状态），网络流仍归线程所有。 */
  function clearVisiblePaint() {
    const entry = streamFor(chat.current);
    if (entry && entry.paintTimer) {
      clearTimeout(entry.paintTimer);
      entry.paintTimer = null;
    }
    if (chat.paintTimer) { clearTimeout(chat.paintTimer); chat.paintTimer = null; }
  }

  function syncActiveStream() {
    const entry = streamFor(chat.current);
    chat.streaming = !!entry;
    chat.abort = entry ? entry.controller : null;
    paintSendState();
  }

  function leaveChat() {
    clearVisiblePaint();
    const wasActive = chat.active, wasStreaming = chat.streaming;
    chat.active = false;
    chat.streaming = false;
    chat.abort = null;
    chat.editing = null;
    chat.current = null;
    chat.attachments = [];
    renderChatAttachChips();
    document.getElementById("app")?.classList.remove("chat-mode");
    paintChatChrome(false);
    if (wasActive || wasStreaming) restoreSendButton();
  }

  function paintChatChrome(on) {
    const show = (id, visible) => {
      const el = document.getElementById(id);
      if (el) el.style.display = visible ? "" : "none";
    };
    show("chain-badge", !on);
    show("rail-toggle", !on);
    // Chat and Work share the same approval contract.  Keeping this control
    // visible in reopened threads lets the next message carry the chosen mode.
    show("approval-btn", true);
    const approvalButton = document.getElementById("approval-btn");
    if (approvalButton) approvalButton.title = on
      ? "当前对话权限：从下一条消息开始生效"
      : "审批档位：只在需要你确认的地方暂停（对新任务生效）";
    d.renderApprovalMenu?.();
    // The same + is the add-content menu in both modes; Work's menu then
    // routes to the context/settings detail sheet. It is never hidden by the
    // chat switch alone.
    show("composer-open", true);
    const addMenu = document.getElementById("composer-add-menu");
    if (addMenu) addMenu.hidden = true;
    const open = document.getElementById("composer-open");
    if (open) open.setAttribute("title", "添加内容");
    const runChip = document.getElementById("run-chip");
    if (runChip && on) runChip.hidden = true;
    if (on) {
      const panel = document.getElementById("attach-panel");
      if (panel) panel.hidden = true;
      if (open) open.setAttribute("aria-expanded", "false");
      document.getElementById("composer-box")?.classList.remove("open-attach");
    }
  }

  function renderChatHead() {
    const title = chat.current && chat.current.title ? chat.current.title : "新对话";
    document.getElementById("tb-title").textContent = title;
    document.getElementById("tb-chips").innerHTML = `<span class="chip">对话</span>`;
  }

  function detachChatChrome() {
    clearVisiblePaint();
    chat.active = false;
    chat.streaming = false;
    chat.abort = null;
    chat.editing = null;
    chat.attachments = [];
    renderChatAttachChips();
    document.getElementById("app")?.classList.remove("chat-mode");
    paintChatChrome(false);
    restoreSendButton();
  }

  function switchToChat() {
    d.retainPreview?.();
    if (chat.current && (chat.current.messages || []).length) {
      chat.active = true;
      chat.editing = null;
      d.renderNav();
      renderChat({ forceBottom: true });
      renderChatHead();
      syncActiveStream();
      paintChatChrome(true);
      const ta = document.getElementById("composer-ta");
      if (ta) { ta.value = ""; d.autosize(ta); ta.placeholder = "给 FCode 发消息…"; }
      paintSendState();
    } else newChat();
  }

  // 统一壳只有一个侧栏,工作模式已退役(2026-11-02 收敛):setUiMode 只负责
  // 把聊天状态摆正(openChat/初始化调用)。侧栏/顶栏文案是静态的,无需投影。
  function setUiMode() {
    d.invalidateView();
    openChatSeq += 1;
    const app = document.getElementById("app");
    app.classList.add("mode-chat");
    app.classList.remove("mode-work");
    d.renderNav();
    d.paintSections();
    if (chat.active && document.getElementById("main")?.dataset.view === "empty") return;
    if (chat.current && (chat.current.messages || []).length) switchToChat();
    else if (!chat.active) newChat();
  }

  function resetForChat() {
    if (d.intake.active) d.closeIntake(false);
    if (d.getSettingsOpen()) d.closeSettingsPage(false);
    d.setLedgerOpen(false);
    if (d.activeSession()) d.detachLive();
    d.setChromeState({ rail: false });
    d.store.key = null;
    d.store.trace = null;
    chat.active = true;
    chat.current = null;
    chat.streaming = false;
    chat.editing = null;
    chat.attachments = [];
    d.renderNav();
  }

  function newChat() {
    d.invalidateView();
    d.retainPreview?.();
    openChatSeq += 1;
    leaveChat();
    resetForChat();
    d.renderMain(d.stageEmptyHtml("向 FCode 提问，或让 FCode 帮你整理思路", { chat: true }), { mode: "empty" });
    paintChatChrome(true);
    document.getElementById("tb-title").textContent = "FCode";
    document.getElementById("tb-chips").innerHTML = "";
    const ta = document.getElementById("composer-ta");
    if (ta) { ta.value = ""; d.autosize(ta); ta.placeholder = "给 FCode 发消息…"; ta.focus(); }
    renderChatAttachChips();
    paintSendState();
    d.paintCtxRing?.();
    d.adoptDefaultChatModel(d.getChatConfig() && d.getChatConfig().default_model);
    d.loadChatModels();
  }

  async function openChat(threadId) {
    d.invalidateView();
    d.retainPreview?.();
    const ticket = ++openChatSeq;
    const epoch = d.getViewEpoch();
    const stillCurrent = () => ticket === openChatSeq && epoch === d.getViewEpoch();
    leaveChat();
    resetForChat();

    // 该线程仍在后台生成：直接投影线程缓存，不重新请求旧快照，也不重复发起回答。
    const live = streams.getByThreadId(threadId);
    if (live && live.thread) {
      chat.current = live.thread;
      chat.active = true;
      paintChatChrome(true);
      renderChatHead();
      renderChat({ forceBottom: true });
      syncActiveStream();
      d.renderNav();
      const ta = document.getElementById("composer-ta");
      if (ta) { ta.value = ""; d.autosize(ta); ta.placeholder = "给 FCode 发消息…"; ta.focus(); }
      paintSendState();
      d.paintCtxRing?.();
      return;
    }

    d.renderMain(`<div class="empty">加载对话…</div>`, { mode: "loading" });
    try {
      const response = await fetch(`/api/chat/threads/${encodeURIComponent(threadId)}`, { cache: "no-store" });
      if (!stillCurrent()) return;
      if (!response.ok) throw new Error(`HTTP ${response.status}`);
      const thread = await response.json();
      if (!stillCurrent()) return;
      chat.current = thread;
      await d.prepareCardRuns(chat.current);
      if (!stillCurrent()) return;
    } catch (error) {
      if (!stillCurrent()) return;
      d.toast("对话加载失败：" + error.message);
      newChat();
      return;
    }
    paintChatChrome(true);
    renderChatHead();
    renderChat({ forceBottom: true });
    d.renderNav();
    const ta = document.getElementById("composer-ta");
    if (ta) { ta.value = ""; d.autosize(ta); ta.placeholder = "给 FCode 发消息…"; ta.focus(); }
    paintSendState();
    d.paintCtxRing?.();
  }

  function renderChat({ forceBottom = false, revealOlder = false } = {}) {
    if (!chat.active) return;
    const thread = chat.current;
    const messages = thread?.messages || [];
    if (!messages.length) {
      mountedChatThread = null;
      firstVisibleId = null;
      d.renderMain(`<div class="chat-empty">${d.aiAvatarHtml("idle", 64)}<div class="chat-empty-mark">FCode</div><p>开始一段对话。对话只回答，不执行工具；需要读写文件或运行命令时，用「委托运行」。</p></div>`, { mode: "chat" });
      return;
    }
    const stick = !revealOlder && (forceBottom || d.nearMainBottom());
    let container = document.querySelector("#main[data-view=chat] > .chat-thread");
    if (!container || mountedChatThread !== thread) {
      d.renderMain('<div class="chat-history-control" hidden><button class="chat-act" type="button" id="chat-load-older"></button></div><div class="chat-thread" aria-live="polite"></div>', { mode: "chat" });
      container = document.querySelector("#main > .chat-thread");
      if (!container) return;
      mountedChatThread = thread;
      historyStart = Math.max(0, messages.length - HISTORY_PAGE_SIZE);
      firstVisibleId = messages[historyStart]?.id ?? null;
      document.getElementById("chat-load-older").addEventListener("click", () => renderChat({ revealOlder: true }));
    } else {
      const anchorIndex = firstVisibleId === null ? -1 : messages.findIndex(m => m.id === firstVisibleId);
      if (anchorIndex >= 0) historyStart = anchorIndex;
      else historyStart = Math.min(historyStart, Math.max(0, messages.length - HISTORY_PAGE_SIZE));
    }
    const anchor = revealOlder ? container.firstElementChild : null;
    const scroller = revealOlder ? document.querySelector(".main") : null;
    // Disable native scroll anchoring only for this controlled prepend.
    // Otherwise Chromium can apply its own adjustment after our explicit one.
    const oldAnchorStyle = scroller?.style.overflowAnchor;
    if (scroller) scroller.style.overflowAnchor = "none";
    const anchorTop = anchor?.getBoundingClientRect().top;
    if (revealOlder) historyStart = Math.max(0, historyStart - HISTORY_PAGE_SIZE);
    firstVisibleId = messages[historyStart]?.id ?? null;
    const control = document.getElementById("chat-load-older");
    if (control) {
      control.parentElement.hidden = historyStart === 0;
      control.textContent = historyStart ? `加载更早消息（剩余 ${historyStart} 条）` : "";
    }
    reconcileChat(container, messages.slice(historyStart), {
      project: d.withRunStatus, card: d.chatCardHtml, render: d.chatMessageHtml, editingId: chat.editing,
    });
    if (scroller) {
      if (anchor?.isConnected && Number.isFinite(anchorTop)) {
        scroller.scrollTo({ top: scroller.scrollTop + anchor.getBoundingClientRect().top - anchorTop, behavior: "instant" });
      }
      // Commit layout before restoring the browser's regular anchoring.
      void scroller.scrollTop;
      scroller.style.overflowAnchor = oldAnchorStyle || "";
    }
    if (stick) requestAnimationFrame(() => {
      if (visible(thread) && container.isConnected) d.scrollMainBottom();
    });
  }

  function renderChatAttachChips() {
    const slot = document.getElementById("chat-attach-chips");
    if (!slot) return;
    slot.hidden = !chat.attachments.length;
    slot.innerHTML = chat.attachments.map((file, index) => `<span class="chat-file">${d.esc(file.name)}<button class="chat-file-x" type="button" data-chat-attach-remove="${index}" title="移除">×</button></span>`).join("");
  }

  async function handleChatFiles(event) {
    const files = [...(event.target.files || [])];
    for (const file of files) {
      if (chat.attachments.length >= 3) { d.toast("最多 3 个附件"); break; }
      if (file.size > 64 * 1024) { d.toast(`${file.name} 超过 64 KiB`); continue; }
      let text;
      try { text = await file.text(); } catch { d.toast(`${file.name} 读取失败`); continue; }
      if (text.includes("\u0000")) { d.toast(`${file.name} 不是纯文本文件`); continue; }
      chat.attachments.push({ name: file.name, text });
    }
    event.target.value = "";
    renderChatAttachChips();
    paintSendState();
  }

  function paintSendState() {
    const btn = document.getElementById("send");
    if (!btn || !chat.active) return;
    if (chat.streaming) {
      const stopping = !!streamFor(chat.current)?.stopping;
      btn.disabled = stopping;
      btn.classList.add("stop");
      btn.title = stopping ? "正在停止，等待执行结果" : "停止生成";
      btn.setAttribute("aria-label", btn.title);
      btn.innerHTML = `<span class="stop-glyph"></span>`;
      return;
    }
    btn.classList.remove("stop");
    btn.title = "发送消息";
    btn.setAttribute("aria-label", "发送消息");
    btn.innerHTML = `<span data-doodle="arrow-up"></span>`;
    d.hydrateDoodles(btn);
    const ta = document.getElementById("composer-ta");
    const hasText = !!(ta && ta.value.trim());
    const health = d.getHealth();
    btn.disabled = !(health && health.live) || (!hasText && !chat.attachments.length);
  }

  function restoreSendButton() {
    const btn = document.getElementById("send");
    if (!btn) return;
    btn.classList.remove("stop");
    btn.title = "发送任务";
    btn.setAttribute("aria-label", "发送任务");
    btn.innerHTML = `<span data-doodle="arrow-up"></span>`;
    d.hydrateDoodles(btn);
    const health = d.getHealth();
    btn.disabled = !(health && health.live);
  }

  function setChatStreaming(on) {
    chat.streaming = on;
    if (on) {
      const chip = document.getElementById("run-chip");
      if (chip) chip.hidden = true;
    }
    paintSendState();
  }

  async function postControl(threadId, action, body) {
    const response = await fetch(`/api/chat/threads/${encodeURIComponent(threadId)}/${action}`, {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body), signal: AbortSignal.timeout(8000),
    });
    if (!response.ok) throw new Error(`HTTP ${response.status}`);
    return response.json();
  }

  async function stopChat() {
    const entry = streamFor(chat.current);
    if (!entry || entry.stopping) return;
    // A legacy stream has no server-side stop endpoint. Once a new server
    // supplies a turn ID, keep reading until its terminal event arrives.
    if (!entry.canStop) {
      entry.controller.abort();
      return;
    }
    entry.stopping = true;
    paintSendState();
    try {
      const reply = await postControl(entry.thread.id, "stop", { assistantId: entry.assistant.id });
      if (!reply.stopRequested) throw new Error("stop not acknowledged");
    } catch {
      if (streamFor(entry.thread) !== entry) return;
      entry.stopping = false;
      if (visible(entry.thread)) {
        paintSendState();
        d.toast("未能确认停止请求，请重试或核对执行状态");
      }
    }
  }

  async function decideChatTool(button) {
    const entry = streamFor(chat.current);
    const approvalId = button.dataset.toolApproval;
    if (!entry || entry.stopping || !approvalId || !entry.thread.id) return;
    const block = entry.assistant.blocks?.find(b =>
      b.status === "awaiting" && b.approval?.approval_id === approvalId);
    if (!block) return;
    const gate = block.approval;
    const refresh = button.hasAttribute("data-tool-refresh");
    if (gate.locked && !(gate.checkOnly && refresh)) return;
    const update = (notice, locked, checkOnly = false) => {
      if (streamFor(entry.thread) !== entry || block.status !== "awaiting") return;
      Object.assign(gate, { notice, locked, checkOnly });
      if (visible(entry.thread)) renderChat();
    };
    if (!refresh) {
      const remember = button.hasAttribute("data-tool-remember");
      const allow = remember || button.hasAttribute("data-tool-allow");
      if (!allow && !button.hasAttribute("data-tool-deny")) return;
      update("正在提交审批…", true);
      try {
        const reply = await postControl(entry.thread.id, "tool-decision", { approvalId, allow, remember });
        if (reply.ok === true) {
          update("已提交，等待工具回执", true);
          return;
        }
      } catch { /* Only a status read is safe after an ambiguous response. */ }
    }
    update("正在核对审批状态…", true);
    try {
      const state = await postControl(entry.thread.id, "tool-status", { approvalId });
      if (state.pending === true) update("审批未提交，请重新选择", false);
      else if (state.pending === false) update("此审批已处理或失效，请核对工具回执", true);
      else throw new Error("invalid approval status");
    } catch {
      update("无法确认审批状态，尚未重复提交", true, true);
    }
  }

  function scheduleChatPaint(entry) {
    if (!entry || !visible(entry.thread)) return;
    entry.paintAssistant = entry.assistant;
    if (entry.paintTimer) return;
    entry.paintTimer = setTimeout(() => {
      entry.paintTimer = null;
      if (!visible(entry.thread)) return;
      paintStreamingAssistant(entry.assistant);
    }, 70);
  }

  function paintStreamingAssistant(assistant) {
    if (!assistant || !chat.current) return;
    if (!(chat.current.messages || []).some(message => message === assistant)) return;
    const node = [...document.querySelectorAll(".chat-msg[data-msg-id]")]
      .find(el => el.dataset.msgId === String(assistant.id));
    if (!node) { renderChat(); return; }
    const limit = messageDisplayLimit(assistant);
    if (limit || node.querySelector(".chat-render-limit")) {
      // In the limited state text-only deltas cannot add approvals; structural
      // events use renderChat normally. Rebuild only upon entering/leaving it.
      if (!limit || !node.querySelector(".chat-render-limit")) renderChat();
      return;
    }
    const stick = d.nearMainBottom();
    if (!patchChatLiveMessage(node, assistant, d.renderMarkdown)) {
      // A new reasoning/body/tool phase changes the message structure. Mount it
      // once; subsequent deltas in that phase stay incremental.
      renderChat();
      return;
    }
    const container = node.closest(".chat-thread");
    if (container) invalidateChatMessage(container, assistant.id);
    if (stick) d.scrollMainBottom();
  }

  /* 把服务端线程合并回仍在前台的同一个线程对象，而不是替换它。
     已匹配 id 的消息以服务端为准；本地 optimistic 消息（尤其刚发出的下一条）
     保留，服务端多出来的旧消息插在 optimistic 尾部之前。 */
  function mergeServerThread(thread, server) {
    if (!thread || !server) return;
    if (Array.isArray(server.messages)) {
      const used = new Set();
      const byId = new Map(server.messages.filter(msg => msg && msg.id).map(msg => [msg.id, msg]));
      const merged = [];
      for (const local of thread.messages || []) {
        const direct = local && local.id ? byId.get(local.id) : null;
        if (direct && !used.has(direct.id)) {
          merged.push(direct);
          used.add(direct.id);
          continue;
        }
        // 服务端可能给 pending 消息分配了新 id；同角色同文本视为同一条。
        const pending = String((local && local.id) || "").startsWith("pending-");
        const match = pending
          ? server.messages.find(msg => msg && !used.has(msg.id)
            && msg.role === local.role
            && String(msg.text || "") === String(local.text || ""))
          : null;
        if (match) {
          merged.push(match);
          used.add(match.id);
        } else {
          merged.push(local);
        }
      }
      const extras = server.messages.filter(msg => msg && !used.has(msg.id));
      if (extras.length) {
        const tail = merged.findIndex(msg => String((msg && msg.id) || "").startsWith("pending-"));
        if (tail >= 0) merged.splice(tail, 0, ...extras);
        else merged.push(...extras);
      }
      thread.messages = merged;
    }
    for (const key of ["id", "title", "model", "budget", "events", "chain_head", "created_at", "updated_at"]) {
      if (server[key] !== undefined && server[key] !== null && server[key] !== "") thread[key] = server[key];
    }
  }

  function pushOptimisticAnswer() {
    chat.current.messages.push({ id: pendingId("pending-assistant"), role: "assistant", text: "", reasoning: "", status: "streaming", usage: {}, error: {} });
  }

  function chatEffortFields() {
    const entry = (d.getChatModels ? d.getChatModels() : []).find(
      model => model && model.key === chatModelChoice.key && model.available);
    return entry && entry.supportsEffort
      ? { effort: chatModelChoice.effort || "medium" }
      : {};
  }

  async function sendChatFromComposer() {
    if (chat.streaming || streamFor(chat.current)) return;
    const health = d.getHealth();
    if (!health || !health.live) { d.toast("回放模式：启动 server.py 后才能对话"); return; }
    const ta = document.getElementById("composer-ta");
    const text = (ta.value || "").trim();
    const attachments = chat.attachments.map(file => ({ name: file.name, text: file.text }));
    if (!text && !attachments.length) return;
    ta.value = "";
    d.autosize(ta);
    chat.attachments = [];
    renderChatAttachChips();
    const threadId = chat.current && chat.current.id ? chat.current.id : null;
    const model = chatModelChoice.key || "mock";
    if (!chat.current) chat.current = { id: null, title: (text || attachments[0].name || "新对话").slice(0, 30), messages: [] };
    if (!chat.current.messages) chat.current.messages = [];
    chat.current.messages.push({ id: pendingId("pending-user"), role: "user", text, attachments: attachments.map(file => ({ name: file.name, bytes: file.text.length })), status: "ok" });
    pushOptimisticAnswer();
    renderChatHead();
    renderChat({ forceBottom: true });
    setChatStreaming(true);
    const auditTarget = parseAuditCommand(text);
    if (auditTarget) {
      // 单一对话框的审计入口:斜杠命令 → 服务器跑审计管线 → 卡片更新状态。
      const assistant = chat.current.messages[chat.current.messages.length - 1];
      try {
        const response = await fetch("/api/audit/run", {
          method: "POST", headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ target: auditTarget }),
        });
        const data = await response.json();
        if (!response.ok) throw new Error(data.error || `HTTP ${response.status}`);
        assistant.text = auditStatusText({ status: "running", job_id: data.job_id });
        renderChat({ forceBottom: true });
        // 轮询上限对齐子进程 900s 超时(460×2s),避免长审计卡片提前停在"进行中"。
        for (let poll = 0; poll < 460; poll++) {
          await new Promise(resolve => setTimeout(resolve, 2000));
          const jobRes = await fetch(`/api/audit/jobs/${encodeURIComponent(data.job_id)}`);
          const job = await jobRes.json();
          if (job.status !== "running") { assistant.text = auditStatusText(job); break; }
        }
      } catch (error) {
        assistant.text = `❌ 审计启动失败:${error.message}`;
      }
      assistant.status = "ok";
      setChatStreaming(false);
      renderChat({ forceBottom: true });
      return;
    }
    await streamChat("/api/chat/send", {
      threadId, text, attachments, model, ...chatEffortFields(),
      approval: d.getApprovalMode ? d.getApprovalMode() : "consequential",
    });
  }

  async function streamChat(url, payload) {
    const threadRef = chat.current;
    const assistant = threadRef && threadRef.messages ? threadRef.messages[threadRef.messages.length - 1] : null;
    if (!assistant || assistant.role !== "assistant") { setChatStreaming(false); return; }
    if (streamFor(threadRef)) return;
    const controller = new AbortController();
    const entry = streams.begin(threadRef, { controller, assistant });
    syncActiveStream();
    try {
      const response = await fetch(url, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(payload), signal: controller.signal });
      if (!response.ok) {
        const error = await response.json().catch(() => ({}));
        throw new Error(error.error || `HTTP ${response.status}`);
      }
      if (!response.body) throw new Error("浏览器没有拿到流式响应");
      const reader = response.body.getReader(), decoder = new TextDecoder();
      let buffer = "";
      while (true) {
        const { done, value } = await reader.read();
        if (done) break;
        buffer += decoder.decode(value, { stream: true });
        let boundary;
        while ((boundary = buffer.indexOf("\n\n")) >= 0) {
          const frame = buffer.slice(0, boundary);
          buffer = buffer.slice(boundary + 2);
          const event = d.parseSseFrame(frame);
          // 事件总是写入它所属的线程；是否绘制由 visible() 决定。
          if (event) handleChatEvent(event, assistant, threadRef, entry);
        }
      }
    } catch (error) {
      if (error.name === "AbortError") {
        entry.aborted = true;
        assistant.status = "cancelled";
        if (!assistant.text) assistant.text = "";
      } else {
        assistant.status = "error";
        assistant.error = { code: "CHAT_FAILED", message: error.message };
        if (visible(threadRef)) d.toast("对话失败：" + error.message);
      }
    } finally {
      const wasVisible = visible(threadRef);
      const generation = entry.generation;
      // 回读属于发起它的那一代回答。同一线程只要开始了新流（例如 done 后
      // 立刻发下一条），旧回读就放弃，不得覆盖新一轮的 optimistic 消息。
      const sameGeneration = () => visible(threadRef)
        && streams.generationFor(threadRef) === generation
        && !streamFor(threadRef);
      streams.end(entry);
      if (assistant.status === "streaming") {
        assistant.status = "error";
        assistant.error = { code: "CHAT_STREAM_ENDED", message: "连接在回答完成前结束" };
      }
      if (wasVisible) syncActiveStream();
      if (entry.aborted && wasVisible) await new Promise(resolve => setTimeout(resolve, 250));
      // 后台回读不得覆盖当前会话；只有仍显示这个线程、且没有新一代流时才合并。
      if (wasVisible && threadRef.id && sameGeneration()) {
        try {
          const response = await fetch(`/api/chat/threads/${encodeURIComponent(threadRef.id)}`, { cache: "no-store" });
          if (response.ok) {
            const thread = await response.json();
            if (sameGeneration() && thread && Array.isArray(thread.messages)) {
              mergeServerThread(threadRef, thread);
            }
          }
        } catch { /* 保留乐观视图 */ }
      }
      if (visible(threadRef)) {
        renderChat();
        renderChatHead();
        d.paintCtxRing?.();
      }
      await loadChatThreads();
    }
  }

  function handleChatEvent(event, assistant, threadRef, entry) {
    if (!threadRef) return;
    if (event.type === "start") entry.canStop = !!(event.can_stop && event.assistant_id && event.thread_id);
    const outcome = applyChatEvent(threadRef, assistant, event);
    if (!visible(threadRef)) {
      if (outcome.render) renderChats();
      return;
    }
    if (outcome.paint) scheduleChatPaint(entry);
    if (outcome.render) {
      if (outcome.head) renderChatHead();
      renderChat();
    }
  }

  function beginChatEdit(messageId) {
    chat.editing = messageId;
    renderChat();
    requestAnimationFrame(() => document.getElementById("chat-edit-input")?.focus());
  }

  function cancelChatEdit() { chat.editing = null; renderChat(); }

  function saveChatEdit(messageId) {
    if (!chat.current || !chat.current.id || streamFor(chat.current)) return;
    const input = document.getElementById("chat-edit-input");
    const text = (input && input.value || "").trim();
    if (!text) { d.toast("消息不能为空"); return; }
    const index = chat.current.messages.findIndex(message => message.id === messageId);
    if (index < 0) return;
    chat.editing = null;
    chat.current.messages = chat.current.messages.slice(0, index);
    chat.current.messages.push({ id: pendingId("pending-user"), role: "user", text, attachments: [], status: "ok" });
    pushOptimisticAnswer();
    renderChat({ forceBottom: true });
    setChatStreaming(true);
    streamChat(`/api/chat/threads/${encodeURIComponent(chat.current.id)}/edit`, { messageId, text, model: chatModelChoice.key || "mock", ...chatEffortFields() });
  }

  function regenerateChat(messageId) {
    if (!chat.current || !chat.current.id || streamFor(chat.current)) return;
    const index = chat.current.messages.findIndex(message => message.id === messageId);
    if (index < 0) return;
    chat.current.messages = chat.current.messages.slice(0, index);
    pushOptimisticAnswer();
    renderChat({ forceBottom: true });
    setChatStreaming(true);
    streamChat(`/api/chat/threads/${encodeURIComponent(chat.current.id)}/regenerate`, { messageId, model: chatModelChoice.key || "mock", ...chatEffortFields() });
  }

  function copyChatMessage(messageId) {
    if (!chat.current) return;
    const message = chat.current.messages.find(item => item.id === messageId);
    if (!message) return;
    d.copyText(chatVisibleText(message.text)).then(ok => d.toast(ok ? "已复制回答" : "复制失败"));
  }

  /* 操作员长期记忆（M1）:/remember 写入、设置页列表与删除。 */
  async function rememberChatMemory(text) {
    const value = String(text || "").trim();
    if (value.length < 2) { d.toast("要记住的内容太短：/remember 一句话"); return false; }
    if (value.length > 600) { d.toast("记忆最多 600 字"); return false; }
    try {
      const response = await fetch("/api/chat/memory", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ text: value }),
      });
      if (!response.ok) {
        const error = await response.json().catch(() => ({}));
        throw new Error(error.error || `HTTP ${response.status}`);
      }
      d.toast("已存入长期记忆 · 设置页可管理");
      return true;
    } catch (error) {
      d.toast("记忆未写入：" + error.message);
      return false;
    }
  }

  async function refreshChatMemory() {
    const list = document.getElementById("settings-memory-list");
    if (!list) return;
    try {
      const response = await fetch("/api/chat/memory", { cache: "no-store" });
      if (!response.ok) throw new Error(`HTTP ${response.status}`);
      const data = await response.json();
      const entries = data.memories || [];
      if (!entries.length) {
        list.innerHTML = '<div class="set-row"><span class="set-row-text"><small>还没有长期记忆——对话里用「/remember 一句话」沉淀。</small></span></div>';
        return;
      }
      list.innerHTML = entries.map(entry => {
        const source = entry.auto ? "自动提炼" : "操作员明示";
        return `<div class="set-row" data-mem-row="${entry.id}">
        <span class="set-row-text"><b>${d.esc(entry.text)}</b><small>${d.esc(entry.created || "")} · ${source} · 相关时注入</small></span>
        <button class="set-action" type="button" data-mem-del="${entry.id}">删除</button>
      </div>`;
      }).join("");
    } catch {
      list.innerHTML = '<div class="set-row"><span class="set-row-text"><small>记忆列表加载失败</small></span></div>';
    }
  }

  async function deleteChatMemory(entryId) {
    if (!entryId) return;
    try {
      const response = await fetch("/api/chat/memory/delete", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ id: entryId }),
      });
      if (!response.ok) throw new Error(`HTTP ${response.status}`);
      d.toast("已删除该条记忆");
    } catch (error) {
      d.toast("删除失败：" + error.message);
    }
    refreshChatMemory();
  }

  function delegateChatMessage(messageId) {
    if (!chat.current) return;
    const message = chat.current.messages.find(item => item.id === messageId);
    if (!message || message.role !== "user") return;
    // Send a reference, not a truncated transcript. The host checks the active branch.
    const origin = { version: "fcode.chat-origin/v2", threadId: chat.current.id, messageId };
    d.startIntake(message.text, { origin });
  }

  return {
    loadChatThreads, renderChats, handleChatDelete, leaveChat, paintChatChrome, renderChatHead,
    detachChatChrome, switchToChat, newChat, openChat, renderChat,
    renderChatAttachChips, handleChatFiles, paintSendState, restoreSendButton, setChatStreaming,
    stopChat, decideChatTool, sendChatFromComposer, streamChat, beginChatEdit, cancelChatEdit, saveChatEdit,
    regenerateChat, copyChatMessage, delegateChatMessage,
    rememberChatMemory, refreshChatMemory, deleteChatMemory,
  };
}
