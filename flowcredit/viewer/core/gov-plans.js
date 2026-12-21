/* Governance dynamic-agent plans: pure render layer for plan cards.
 *
 * The server owns the plan facts (objective, envelope, agents/steps, status,
 * chain head, events). This module only renders those facts for the team
 * surface and dialogue proposal card; no execution path exists here.
 */
"use strict";

import { esc, num } from "./format.js";

const PLAN_STATUS = {
  proposed: ["warn", "待批准"],
  approved: ["live", "已批准"],
  executing: ["live", "执行中"],
  completed: ["ok", "已完成"],
  failed: ["bad", "失败"],
  rejected: ["", "已拒绝"],
  cancelled: ["", "已取消"],
};

const STEP_STATUS = {
  pending: ["待执行", ""],
  ready: ["就绪", ""],
  running: ["执行中", "live"],
  succeeded: ["完成", "ok"],
  failed: ["失败", "bad"],
  skipped: ["已跳过", ""],
};

export function planStatusLabel(status) {
  return (PLAN_STATUS[status] || ["", status || "状态未确认"])[1];
}

export function planStatusTone(status) {
  return (PLAN_STATUS[status] || ["", ""])[0];
}

function envelopeText(envelope) {
  if (!envelope || typeof envelope !== "object") return "";
  const parts = [];
  if (envelope.max_agents) parts.push(`≤ ${num(envelope.max_agents)} 个子代理`);
  if (envelope.max_total_calls) parts.push(`≤ ${num(envelope.max_total_calls)} 次调用`);
  return parts.join(" · ");
}

function agentTitle(step, index) {
  const label = String(step.label || "").trim();
  return label || `子代理 ${index + 1}`;
}

function capabilityChips(step) {
  const caps = Array.isArray(step.capabilities) ? step.capabilities : [];
  if (!caps.length) return "";
  return `<span class="gov-plan-caps">${caps.map(cap =>
    `<code>${esc(cap)}</code>`).join("")}</span>`;
}

function stepRow(step, index, steps) {
  const [label, tone] = STEP_STATUS[step.status] || [step.status || "未知", ""];
  const deps = Array.isArray(step.deps) ? step.deps : [];
  const depText = deps.length
    ? `依赖 ${deps.map(dep => `#${num(dep)}`).join("、")}` : "";
  const budget = step.definition && step.definition.budget
    ? Object.entries(step.definition.budget)
        .map(([key, value]) => `${key === "calls" ? "调用" : "秒数"} ${num(value)}`).join(" · ")
    : "";
  const checks = Array.isArray(step.checks) && step.checks.length
    ? step.checks.length : 0;
  const run = step.run_id
    ? `<code class="gov-plan-run">${esc(step.run_id)}</code>` : "";
  const error = step.status === "failed" && step.result && step.result.error
    ? `<p class="gov-plan-step-error">${esc(String(step.result.error).slice(0, 240))}</p>` : "";
  // Legacy plan rows carry only objective; show it instead of a blank brief.
  const brief = String(step.brief || step.objective || "").trim();
  return `<li class="gov-plan-step ${esc(step.status || "")}" data-plan-step="${num(step.seq || index + 1)}">
    <div class="gov-plan-step-head">
      <span class="gov-plan-step-no">#${num(step.seq || index + 1)}</span>
      <b>${esc(agentTitle(step, index))}</b>
      <span class="gov-plan-state ${esc(tone)}">${esc(label)}</span>
      <span class="grow"></span>
      ${run}
    </div>
    ${brief ? `<p class="gov-plan-step-brief">${esc(brief.slice(0, 300))}</p>` : ""}
    <div class="gov-plan-step-meta">
      ${step.agent_type ? `<span>执行器 <code>${esc(step.agent_type)}</code></span>` : ""}
      ${capabilityChips(step)}
      ${depText ? `<span>${esc(depText)}</span>` : ""}
      ${budget ? `<span>${esc(budget)}</span>` : ""}
      ${checks ? `<span>宿主检查 ${num(checks)} 项</span>` : ""}
    </div>
    ${error}
  </li>`;
}

/* One plan card. `opts.busy` disables actions during a request in flight. */
export function govPlanCardHtml(plan, opts = {}) {
  if (!plan || typeof plan !== "object") return "";
  const id = String(plan.id || "");
  if (!id) return "";
  const steps = Array.isArray(plan.steps) ? plan.steps : [];
  const status = String(plan.status || "");
  const tone = planStatusTone(status);
  const busy = !!opts.busy;
  const envelope = envelopeText(plan.envelope);
  const counts = plan.step_counts || {};
  const summary = Object.entries(counts)
    .filter(([key]) => key !== "pending")
    .map(([key, value]) => `${STEP_STATUS[key] ? STEP_STATUS[key][0] : key} ${num(value)}`)
    .join(" · ");
  const actions = [];
  if (status === "proposed") {
    actions.push(`<button class="gov-wb-button strong" type="button"
      data-gov-plan-approve="${esc(id)}"${busy ? " disabled" : ""}>批准并派发</button>`);
    actions.push(`<button class="gov-wb-button quiet" type="button"
      data-gov-plan-reject="${esc(id)}"${busy ? " disabled" : ""}>拒绝</button>`);
  }
  if (["proposed", "approved", "executing"].includes(status)) {
    actions.push(`<button class="gov-wb-button quiet" type="button"
      data-gov-plan-cancel="${esc(id)}"${busy ? " disabled" : ""}>取消计划</button>`);
  }
  const chain = plan.chain_intact === false
    ? `<span class="gov-plan-chain bad">计划链校验失败</span>`
    : (plan.chain_count ? `<span class="gov-plan-chain">事件 ${num(plan.chain_count)} · 链完整</span>` : "");
  return `<article class="gov-plan" data-gov-plan="${esc(id)}" data-plan-status="${esc(status)}">
    <header class="gov-plan-head">
      <span class="gov-proposal-tag">计划</span>
      <b class="gov-plan-objective">${esc(String(plan.objective || "未命名计划").slice(0, 200))}</b>
      <span class="gov-plan-state ${esc(tone)}">${esc(planStatusLabel(status))}</span>
      <span class="grow"></span>
      ${chain}
    </header>
    <div class="gov-plan-facts">
      ${plan.target ? `<span>目标 <code>${esc(String(plan.target).slice(0, 200))}</code></span>` : ""}
      ${envelope ? `<span>信封 ${esc(envelope)}</span>` : ""}
      ${steps.length ? `<span>${num(steps.length)} 个子代理</span>` : ""}
      ${summary ? `<span>${esc(summary)}</span>` : ""}
      ${plan.planner_model ? `<span>规划模型 <code>${esc(plan.planner_model)}</code></span>` : ""}
    </div>
    ${plan.error ? `<p class="gov-plan-error">${esc(String(plan.error).slice(0, 300))}</p>` : ""}
    <ol class="gov-plan-steps">${steps.map(stepRow).join("")}</ol>
    ${actions.length ? `<div class="gov-plan-actions">${actions.join("")}</div>` : ""}
    <p class="gov-plan-note">计划由主代理提出、宿主校验；批准后按依赖派发，每步完成由宿主检查判定。取消只停排队，不终止已派发的运行。</p>
  </article>`;
}

export function govPlanListHtml(plans, opts = {}) {
  const list = Array.isArray(plans) ? plans : [];
  if (!list.length) {
    return `<div class="gov-empty-state"><b>还没有计划</b><span>在治理对话里描述一个多步骤目标，主代理会生成动态子代理计划供确认。</span></div>`;
  }
  return `<div class="gov-plan-list">${list.map(plan => govPlanCardHtml(plan, opts)).join("")}</div>`;
}

/* Proposal message integration: a plan proposal is just a plan card. */
export function govPlanProposalHtml(message, opts = {}) {
  const plan = message && message.plan;
  if (!plan) return "";
  return govPlanCardHtml(plan, opts);
}