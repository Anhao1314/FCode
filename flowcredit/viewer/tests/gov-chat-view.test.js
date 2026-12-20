import test from "node:test";
import assert from "node:assert/strict";

import {
  GOV_PROPOSAL_NOTE, govProposalAction, govProposalState, govProposalHtml, govChatEntryHtml,
} from "../core/gov-chat-view.js";
import { govComposerCheck, commandCheck, GOV_CHAT_HINT, GOV_EMPTY_HINT } from "../core/gov-composer.js";
import { govSurfaceSwitchHtml } from "../core/gov-workbench.js";

const proposal = {
  id: "m-1",
  role: "assistant",
  text: "我建议先对目标做一次审计。",
  status: "ok",
  action: { kind: "gov", bot_id: "auditor", target: "/repo/app", action: "audit", reason: "首次接触，先取证" },
};

test("提案：只有 kind=gov 的消息才带执行入口", () => {
  assert.equal(govProposalAction(null), null);
  assert.equal(govProposalAction({ role: "assistant", text: "hi" }), null);
  assert.equal(govProposalAction({ action: { kind: "other" } }), null);
  assert.equal(govProposalAction(proposal).target, "/repo/app");
});

test("提案状态：open → busy → confirmed，本地忽略优先", () => {
  assert.equal(govProposalState(proposal), "open");
  assert.equal(govProposalState(proposal, { busy: true }), "busy");
  assert.equal(govProposalState({ ...proposal, run: { run_id: "run-9" } }), "confirmed");
  assert.equal(govProposalState(proposal, { dismissed: true }), "dismissed");
  assert.equal(govProposalState({ ...proposal, run: { run_id: "run-9" } }, { dismissed: true }), "dismissed");
});

test("提案卡：未确认时给确认/忽略两个动作，并写明语义边界", () => {
  const html = govProposalHtml(proposal);
  assert.match(html, /data-gov-confirm="m-1"/);
  assert.match(html, /data-gov-dismiss="m-1"/);
  assert.match(html, /data-gov-proposal-state="open"/);
  assert.ok(html.includes(GOV_PROPOSAL_NOTE));
  assert.match(html, /\/repo\/app/);
  assert.match(html, /auditor/);
});

test("提案卡：确认中/已发起/已忽略都不再给可点动作", () => {
  const busy = govProposalHtml(proposal, { busy: true });
  assert.doesNotMatch(busy, /data-gov-confirm/);
  assert.match(busy, /aria-busy="true"/);
  const confirmed = govProposalHtml({ ...proposal, run: { run_id: "run-9" } });
  assert.doesNotMatch(confirmed, /data-gov-confirm/);
  assert.match(confirmed, /run-9/);
  const dismissed = govProposalHtml(proposal, { dismissed: true });
  assert.doesNotMatch(dismissed, /data-gov-confirm/);
  assert.match(dismissed, /已忽略/);
});

test("提案卡：没有提案的消息不渲染任何执行入口", () => {
  assert.equal(govProposalHtml({ id: "m-2", role: "assistant", text: "只是回答" }), "");
  assert.equal(govProposalHtml({ id: "m-3", role: "assistant", action: { kind: "chat" } }), "");
});

test("消息条目：助手带吉祥物头像、思考过程与复制操作，但不带 Chat 专属动作", () => {
  const html = govChatEntryHtml({
    id: "m-4", role: "assistant", status: "ok",
    text: "结论如下", reasoning: "先看证据", usage: { total_tokens: 12 },
  });
  assert.match(html, /chat-msg assistant/);
  assert.match(html, /ai-avatar|avatar/);
  assert.match(html, /思考过程/);
  assert.match(html, /data-gov-copy="m-4"/);
  assert.doesNotMatch(html, /data-chat-copy/);
  assert.doesNotMatch(html, /data-chat-regen/);
  assert.doesNotMatch(html, /data-chat-edit/);
  assert.doesNotMatch(html, /data-chat-delegate/);
  const streaming = govChatEntryHtml({ id: "m-s", role: "assistant", status: "streaming", text: "生成中" });
  assert.doesNotMatch(streaming, /data-gov-copy/);
});

test("消息条目：用户气泡不带编辑/转为委托", () => {
  const html = govChatEntryHtml({ id: "m-5", role: "user", text: "帮我看看这个目标" });
  assert.match(html, /chat-msg user/);
  assert.match(html, /帮我看看这个目标/);
  assert.doesNotMatch(html, /data-chat-edit/);
  assert.doesNotMatch(html, /data-chat-delegate/);
});

test("消息条目：助手消息的提案卡挂在回答里", () => {
  const html = govChatEntryHtml(proposal);
  assert.match(html, /data-gov-proposal="m-1"/);
  assert.match(html, /我建议先对目标做一次审计/);
});

test("输入分流：自然语言默认交给治理对话；旧斜杠命令保留隐藏兼容", () => {
  assert.deepEqual(govComposerCheck(""), { ok: false, hint: GOV_EMPTY_HINT, mode: "empty" });
  assert.match(GOV_EMPTY_HINT, /帮我审计/);
  assert.match(GOV_CHAT_HINT, /自动选择角色与动作/);
  const chat = govComposerCheck("帮我审计这个仓库");
  assert.equal(chat.ok, true);
  assert.equal(chat.mode, "chat");
  assert.equal(chat.hint, GOV_CHAT_HINT);
  const command = govComposerCheck("/挖洞 /repo/app");
  assert.equal(command.ok, true);
  assert.equal(command.mode, "command");
  assert.equal(command.hint, commandCheck("/挖洞 /repo/app").hint);
  // 命令台的契约本身不变：未知斜杠词仍然不可发送。
  assert.equal(govComposerCheck("/没有这个命令").ok, false);
  assert.equal(govComposerCheck("/挖洞").ok, false);
});

test("侧栏治理面：审计台不再是侧栏的一个面", () => {
  const html = govSurfaceSwitchHtml("dialog");
  assert.doesNotMatch(html, /审计台/);
  assert.match(html, /data-gov-mode="dialog"/);
  assert.match(html, /data-gov-mode="team"/);
  assert.match(html, /data-gov-mode="evolution"/);
});
