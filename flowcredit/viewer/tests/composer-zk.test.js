"use strict";

import test from "node:test";
import assert from "node:assert/strict";

import {
  LARGE_PASTE_CHARS, DRAFT_TTL_MS, DRAFT_MAX_SCOPES,
  normalizeFollowupMode, followupDelivery, followupDeliveryInfo, followupSendTitle,
  composerPlaceholder, isImeComposing, shouldStartHistoryOnUp, historyEntries,
  stepPromptHistory, zkComposerKeyAction, sendButtonModel,
  normalizeChatQueueState, chatQueueHeaderModel, CHAT_QUEUE_PAUSE_REASONS,
  parseDraftStore, putDraft, dropDraft,
  isLargePasteText, isTabularClipboard, pastedTextFileName, hasExternalFilesInDrag,
  computeDropIndex,
} from "../core/composer-zk.js";

test("followupMode 归一化：仅 guide 为插话引导，其余一律 queue", () => {
  assert.equal(normalizeFollowupMode("guide"), "guide");
  assert.equal(normalizeFollowupMode("queue"), "queue");
  assert.equal(normalizeFollowupMode(undefined), "queue");
  assert.equal(normalizeFollowupMode("startNow"), "queue");
});

test("followupDelivery 对齐 ZCode _G：默认 queue 时 ⌘Enter 切 steer，guide 时 ⌘Enter 切 queue", () => {
  assert.equal(followupDelivery("queue", false), "queue");
  assert.equal(followupDelivery("queue", true), "steer");
  assert.equal(followupDelivery("guide", false), "steer");
  assert.equal(followupDelivery("guide", true), "queue");
});

test("投递文案说明真实边界（下一轮优先而非硬中断）", () => {
  assert.equal(followupDeliveryInfo("steer").label, "优先插话");
  assert.match(followupDeliveryInfo("steer").hint, /下一轮优先/);
  assert.equal(followupDeliveryInfo("queue").label, "加入队列");
  assert.match(followupSendTitle("steer"), /⌘Enter 改为加入队列/);
  assert.match(followupSendTitle("queue"), /⌘Enter 改为优先插话/);
});

test("placeholder 仅在运行/流式态变化，空闲/治理态原样保留精确契约", () => {
  assert.equal(composerPlaceholder({ mode: "chat", base: "给 FCode 发消息…" }), "给 FCode 发消息…");
  assert.equal(composerPlaceholder({ mode: "work", base: "描述你想完成的任务…" }), "描述你想完成的任务…");
  assert.equal(composerPlaceholder({ mode: "gov", running: true, base: "直接描述你想治理什么…" }), "直接描述你想治理什么…");
  assert.match(composerPlaceholder({ mode: "chat", running: true, base: "给 FCode 发消息…" }), /排队后续消息/);
  assert.match(composerPlaceholder({ mode: "running", running: true, followupMode: "queue" }), /排队后续修改/);
  assert.match(composerPlaceholder({ mode: "running", running: true, followupMode: "guide" }), /引导当前任务/);
});

test("IME composition 中不触发提交路由", () => {
  assert.equal(isImeComposing({ key: "Enter", isComposing: true }), true);
  assert.equal(isImeComposing({ key: "Enter", keyCode: 229 }), true);
  assert.equal(isImeComposing({ key: "Enter" }, true), true);
  assert.equal(isImeComposing({ key: "Enter" }), false);
  for (const ev of [{ key: "Enter", isComposing: true }, { key: "Enter", keyCode: 229 }]) {
    assert.equal(zkComposerKeyAction(ev, {}).type, "ime");
  }
  assert.equal(zkComposerKeyAction({ key: "Enter" }, { composing: true }).type, "ime");
});

test("历史导航：输入非空且不在历史态不劫持 ↑；空输入或历史态可进入", () => {
  assert.equal(shouldStartHistoryOnUp("", null), true);
  assert.equal(shouldStartHistoryOnUp("已经写了两行的草稿", null), false);
  assert.equal(shouldStartHistoryOnUp("回显的历史文本", 2), true);
  assert.equal(zkComposerKeyAction({ key: "ArrowUp" }, { text: "草稿", historyIndex: null, historyAvailable: true }).type, "none");
  assert.equal(zkComposerKeyAction({ key: "ArrowUp" }, { text: "", historyIndex: null, historyAvailable: true }).type, "history-up");
  assert.equal(zkComposerKeyAction({ key: "ArrowDown" }, { text: "", historyIndex: null, historyAvailable: true }).type, "none");
  assert.equal(zkComposerKeyAction({ key: "ArrowDown" }, { text: "x", historyIndex: 0, historyAvailable: true }).type, "history-down");
  // 修饰键组合不触发历史
  assert.equal(zkComposerKeyAction({ key: "ArrowUp", metaKey: true }, { text: "", historyIndex: null, historyAvailable: true }).type, "none");
  assert.equal(zkComposerKeyAction({ key: "ArrowUp", shiftKey: true }, { text: "", historyIndex: null, historyAvailable: true }).type, "none");
});

test("stepPromptHistory：sen 索引推进、首尾边界与草稿恢复", () => {
  const entries = ["  第一条  ", "", "第二条", 123, "第三条"];
  assert.deepEqual(historyEntries(entries), ["第一条", "第二条", "第三条"]);
  assert.deepEqual(historyEntries([]), []);
  // Up 首次进最后一条
  assert.deepEqual(stepPromptHistory({ entries, index: null, direction: "up" }), { handled: true, index: 2, value: "第三条" });
  assert.deepEqual(stepPromptHistory({ entries, index: 2, direction: "up" }), { handled: true, index: 1, value: "第二条" });
  // 顶部夹紧到 0
  assert.deepEqual(stepPromptHistory({ entries, index: 0, direction: "up" }), { handled: true, index: 0, value: "第一条" });
  // Down 推进并在越过末条后恢复草稿
  assert.deepEqual(stepPromptHistory({ entries, index: 1, direction: "down", draft: "旧草稿" }), { handled: true, index: 2, value: "第三条" });
  assert.deepEqual(stepPromptHistory({ entries, index: 2, direction: "down", draft: "旧草稿" }), { handled: true, index: null, value: "旧草稿" });
  // 不在历史态按 Down 不劫持
  assert.deepEqual(stepPromptHistory({ entries, index: null, direction: "down" }), { handled: false, index: null, value: null });
  // 空历史不拦截
  assert.equal(stepPromptHistory({ entries: [], index: null, direction: "up" }).handled, false);
});

test("historyEntries 上限 30 条（对齐 ZCode Ltn）", () => {
  const many = Array.from({ length: 50 }, (_, i) => `p${i + 1}`);
  const out = historyEntries(many);
  assert.equal(out.length, 30);
  assert.equal(out[0], "p21");
  assert.equal(out.at(-1), "p50");
});

test("zkComposerKeyAction：Enter / Shift+Enter / ⌘Enter / 菜单委托 / Escape", () => {
  assert.deepEqual(zkComposerKeyAction({ key: "Enter" }, { followupMode: "queue" }), {
    type: "submit", modified: false, delivery: "queue",
  });
  assert.deepEqual(zkComposerKeyAction({ key: "Enter", metaKey: true }, { followupMode: "queue" }), {
    type: "submit", modified: true, delivery: "steer",
  });
  assert.deepEqual(zkComposerKeyAction({ key: "Enter", ctrlKey: true }, { followupMode: "guide" }), {
    type: "submit", modified: true, delivery: "queue",
  });
  assert.deepEqual(zkComposerKeyAction({ key: "Enter", shiftKey: true }, {}), { type: "newline" });
  assert.deepEqual(zkComposerKeyAction({ key: "Enter", shiftKey: true, metaKey: true }, {}), { type: "newline" });
  assert.equal(zkComposerKeyAction({ key: "Enter" }, { slashOpen: true }).type, "delegate-slash");
  assert.equal(zkComposerKeyAction({ key: "Escape" }, { slashOpen: true }).type, "delegate-slash");
  // Escape 仅在历史态时用于退出历史；否则交还全局处理器关菜单
  assert.equal(zkComposerKeyAction({ key: "Escape" }, { historyIndex: 1 }).type, "history-reset");
  assert.equal(zkComposerKeyAction({ key: "Escape" }, { historyIndex: null }).type, "none");
});

test("sendButtonModel — ZCode Mr 规则：chat 流式空输入用 legacy stop，输入后变排队发送", () => {
  const base = { mode: "chat", streaming: true, text: "", attachmentCount: 0, healthLive: true };
  const stopModel = sendButtonModel(base);
  assert.equal(stopModel.kind, "legacy");
  assert.equal(stopModel.paint, "chat");
  assert.equal(stopModel.action, "stop-chat");

  const typed = sendButtonModel({ ...base, text: "补充一下边界情况" });
  assert.equal(typed.kind, "send");
  assert.equal(typed.action, "chat-followup");
  assert.equal(typed.disabled, false);
  assert.match(typed.title, /当前回复结束后自动发出/);

  // 仅有附件也视为 hasContent（与 sendChatFromComposer 支持纯附件一致）
  const withAtt = sendButtonModel({ ...base, attachmentCount: 1 });
  assert.equal(withAtt.action, "chat-followup");
  assert.equal(withAtt.disabled, false);

  // 服务离线时排队键禁用
  assert.equal(sendButtonModel({ ...base, text: "hi", healthLive: false }).disabled, true);
  // 流式结束回到 legacy 空闲发送态
  assert.equal(sendButtonModel({ ...base, streaming: false }).action, "submit");
});

test("sendButtonModel — Work 运行态：空输入显示停止方块，有文本显示排队/插话键", () => {
  const running = { mode: "running", running: true, text: "", attachmentCount: 0, healthLive: true, followupMode: "queue" };
  const stop = sendButtonModel(running);
  assert.equal(stop.kind, "stop");
  assert.equal(stop.action, "stop-work");
  assert.equal(stop.icon, "stop");
  assert.equal(stop.disabled, false);
  assert.match(stop.title, /⌘\./);

  const stopping = sendButtonModel({ ...running, stopRequested: true });
  assert.equal(stopping.disabled, true);
  assert.equal(stopping.label, "已请求停止");

  // 运行中只带附件不应启用（Work /messages 仅提交文本）
  assert.equal(sendButtonModel({ ...running, attachmentCount: 2 }).action, "stop-work");

  const queueSend = sendButtonModel({ ...running, text: "下一步改测试" });
  assert.equal(queueSend.action, "run-followup");
  assert.equal(queueSend.delivery, "queue");
  assert.equal(queueSend.label, "加入队列");
  assert.equal(queueSend.disabled, false);

  // ⌘ 按住时按钮文案实时变为优先插话（对齐 ZCode modifierPressed）
  const steerSend = sendButtonModel({ ...running, text: "下一步改测试", modifierPressed: true });
  assert.equal(steerSend.delivery, "steer");
  assert.equal(steerSend.label, "优先插话");

  // 离线禁用后续发送
  assert.equal(sendButtonModel({ ...running, text: "下一步改测试", healthLive: false }).disabled, true);
});

test("sendButtonModel — gov 与 work 空闲态保持 legacy / 原有可用性", () => {
  assert.equal(sendButtonModel({ mode: "gov", streaming: true }).paint, "gov");
  assert.equal(sendButtonModel({ mode: "gov", text: "审计这个仓库" }).paint, "gov");
  const idleWork = sendButtonModel({ mode: "work", text: "", healthLive: true });
  assert.equal(idleWork.action, "submit");
  assert.equal(idleWork.disabled, false, "Work 首页空输入仍可点击并弹既有提示");
  assert.equal(sendButtonModel({ mode: "work", text: "", healthLive: false }).disabled, true);
});

test("对话本地队列归一化与暂停原因文案", () => {
  const raw = {
    items: [
      { id: "a", text: " 第一条 ", attachments: [{ name: "a.txt", text: "hi" }, { bad: 1 }] },
      { id: "b", text: "   " },
      { bad: true },
      { id: "c", text: "第二条" },
    ],
    paused: true,
    pauseReason: CHAT_QUEUE_PAUSE_REASONS.error,
    collapsed: false,
    editingId: "a",
  };
  const q = normalizeChatQueueState(raw);
  assert.equal(q.items.length, 2);
  assert.equal(q.items[0].text, " 第一条 ");
  assert.deepEqual(q.items[0].attachments, [{ name: "a.txt", text: "hi" }]);
  assert.equal(q.paused, true);
  const head = chatQueueHeaderModel(q, { streaming: false });
  assert.equal(head.count, 2);
  assert.equal(head.title, "待发送消息 · 2 条");
  assert.match(head.banner, /未能发出/);
  assert.equal(head.resumeLabel, "继续发送队列");

  // 无消息时 paused 强制为 false 且不显示托盘
  assert.equal(normalizeChatQueueState({ items: [], paused: true }).paused, false);
  assert.equal(chatQueueHeaderModel({ items: [] }).visible, false);
  assert.equal(chatQueueHeaderModel(q).banner.includes("中断了当前回复") || q.pauseReason === CHAT_QUEUE_PAUSE_REASONS.error, true);
  const manualQ = { ...q, pauseReason: "" };
  assert.match(chatQueueHeaderModel(manualQ).banner, /中断了当前回复/);
});

test("草稿存储：过期清理、空白忽略、容量上限与不可变更新", () => {
  const now = 1_700_000_000_000;
  const raw = JSON.stringify({
    good: { text: " 草稿一 ", updatedAt: now - 1000 },
    empty: { text: "   ", updatedAt: now - 1000 },
    stale: { text: "过期了", updatedAt: now - DRAFT_TTL_MS - 10 },
    bad: "not-an-object",
  });
  const parsed = parseDraftStore(raw, now);
  assert.deepEqual(Object.keys(parsed), ["good"]);
  assert.equal(parsed.good.text, " 草稿一 ");
  assert.deepEqual(parseDraftStore("{broken json"), {});
  assert.deepEqual(parseDraftStore("[1,2,3]"), {});
  assert.deepEqual(parseDraftStore("null"), {});

  const s1 = putDraft({}, "chat:1", "你好", now);
  assert.equal(s1["chat:1"].text, "你好");
  // 空字符串清除对应 scope
  const s2 = putDraft(s1, "chat:1", "   ", now + 1);
  assert.deepEqual(s2, {});
  assert.deepEqual(s1["chat:1"].text, "你好", "原对象不被修改");

  // 超出 maxScopes 时淘汰最旧
  let many = {};
  for (let i = 0; i < DRAFT_MAX_SCOPES + 5; i++) {
    many = putDraft(many, `s${i}`, `t${i}`, now + i);
  }
  assert.equal(Object.keys(many).length, DRAFT_MAX_SCOPES);
  assert.equal(many.s0, undefined);
  assert.ok(many[`s${DRAFT_MAX_SCOPES + 4}`]);

  const dropped = dropDraft(many, "s10");
  assert.equal(dropped.s10, undefined);
  assert.ok(many.s10);
});

test("长文本粘贴阈值、表格剪贴板豁免、文件名格式与拖拽类型判定", () => {
  assert.equal(isLargePasteText("x".repeat(LARGE_PASTE_CHARS - 1)), false);
  assert.equal(isLargePasteText("x".repeat(LARGE_PASTE_CHARS)), true);
  assert.equal(isLargePasteText(null), false);

  assert.equal(isTabularClipboard("a\tb\nc\td", ""), true);
  assert.equal(isTabularClipboard("plain paragraph", "<xml><Excel.Sheet>"), true);
  assert.equal(isTabularClipboard("plain paragraph", ""), false);
  assert.equal(isTabularClipboard("", "<Excel.Sheet>"), false);

  const name = pastedTextFileName(new Date(2026, 11, 26, 9, 5, 7));
  assert.equal(name, "pasted-text-2026-12-26-09-05-07.txt");

  assert.equal(hasExternalFilesInDrag(["Files", "text/plain"]), true);
  assert.equal(hasExternalFilesInDrag({ contains: t => t === "Files" }), true);
  assert.equal(hasExternalFilesInDrag(["text/plain"]), false);
  assert.equal(hasExternalFilesInDrag(null), false);
});

test("computeDropIndex：拖后重排目标索引（移除自身再算 before/after）", () => {
  const list = [{ id: "a" }, { id: "b" }, { id: "c" }, { id: "d" }];
  assert.equal(computeDropIndex(list, "d", "b", false), 1);
  assert.equal(computeDropIndex(list, "a", "c", true), 2);
  assert.equal(computeDropIndex(list, "a", "d", true), 3);
  assert.equal(computeDropIndex(list, "x", "b", false), null);
});
