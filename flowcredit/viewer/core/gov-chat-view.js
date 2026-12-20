/* 治理对话的纯渲染层：消息条目与提案确认卡。
 *
 * 消息本体复用 core/chat-view.js 的 chatMessageHtml —— 与 Chat 区同一套
 * 吉祥物头像、流式思考过程、工具卡与排版；这里只补治理语义独有的部分：
 * 模型可以对话与提案，发起审计仍由宿主侧确认（POST …/confirm）。
 * 没有 action.kind === "gov" 的消息不渲染提案卡，也没有任何执行路径。
 */
"use strict";

import { esc } from "./format.js";
import { chatMessageHtml } from "./chat-view.js";

export const GOV_PROPOSAL_NOTE = "模型根据你的意图自动选择角色与动作；确认后由宿主派给团队。";

/* 提案动作：只有服务端标注 kind="gov" 的消息才带执行入口。 */
export function govProposalAction(message) {
  const action = message && message.action;
  if (!action || typeof action !== "object") return null;
  if (action.kind !== "gov") return null;
  return action;
}

/* open → 可确认；busy → 确认请求在途；confirmed → 服务端已挂 run；
   dismissed → 操作员本地忽略（后端没有拒绝接口，只是不再显示按钮）。 */
export function govProposalState(message, opts = {}) {
  if (opts.dismissed) return "dismissed";
  if (opts.busy) return "busy";
  if (message && message.run) return "confirmed";
  return "open";
}

export function govProposalHtml(message, opts = {}) {
  const action = govProposalAction(message);
  if (!action) return "";
  const id = esc(message.id || "");
  const state = govProposalState(message, opts);
  const facts = [
    ["目标", action.target || "未指定"],
    ["执行者", action.bot_id || "auditor"],
    ["动作", action.action || "audit"],
  ];
  const reason = action.reason
    ? `<p class="gov-proposal-reason">${esc(action.reason)}</p>` : "";
  const actionLabel = ({ audit: "审计", verify: "复核验证", analyze: "分析" })[action.action]
    || action.action || "治理运行";
  const run = message.run || {};
  const runId = run.run_id || run.id || "";
  const actions = state === "open"
    ? `<button class="gov-wb-button strong" type="button" data-gov-confirm="${id}">确认交给团队</button>
       <button class="gov-wb-button quiet" type="button" data-gov-dismiss="${id}">暂不发起</button>`
    : state === "busy"
      ? `<button class="gov-wb-button strong" type="button" disabled aria-busy="true">正在发起…</button>`
      : state === "confirmed"
        ? `<span class="gov-proposal-state">已发起${runId ? ` · ${esc(String(runId))}` : ""}</span>`
        : `<span class="gov-proposal-state">已忽略，本次不发起</span>`;
  return `<div class="gov-proposal is-${state}" data-gov-proposal="${id}" data-gov-proposal-state="${state}">
    <div class="gov-proposal-head"><span class="gov-proposal-tag">提案</span><b>发起${esc(actionLabel)}</b></div>
    <dl class="gov-proposal-facts">${facts.map(([key, value]) => `<div><dt>${key}</dt><dd>${esc(String(value))}</dd></div>`).join("")}</dl>
    ${reason}
    <div class="gov-proposal-actions">${actions}</div>
    <p class="gov-proposal-note">${GOV_PROPOSAL_NOTE}</p>
  </div>`;
}

/* 一条治理对话消息：助手消息带吉祥物头像、思考过程、工具卡与提案卡；
   治理线程只提供复制回答，不渲染绑定 Chat 线程的编辑 / 转为委托 / 重新生成。 */
export function govChatEntryHtml(message, opts = {}) {
  if (!message) return "";
  const id = message.id ? esc(String(message.id)) : "";
  const proposal = message.role === "assistant" ? govProposalHtml(message, opts) : "";
  const copyAction = message.role === "assistant" && message.status !== "streaming" && id
    ? `<button class="chat-act" type="button" data-gov-copy="${id}">复制</button>`
    : "";
  return chatMessageHtml(message, null, proposal, { actions: false, extraActionsHtml: copyAction });
}
