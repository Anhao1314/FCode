/* Evolution Lab projections: lineage, hard gates and receipts.
 *
 * Pure functions. The server owns the ledger and arena facts; this module only
 * decides how to present them. No candidate patch is ever inserted as HTML.
 *
 * GOV-UI-07：候选收据从「卡片 + 四个指标盒 + 左侧时间轨」改成 Kimi 式列表行——
 * 一行读完（genome / 裁决 / 变异 / KPI / 理由），硬门禁与补丁收进二级折叠。
 * active genome 从卡片收成标题下的一行事实，页面主任务只有「跑一代 / 晋级」。
 */

import { esc, num, shortHash } from "./format.js";

const DECISION = {
  eligible: ["可晋级", "ok"],
  rejected: ["已拒绝", "bad"],
};

/* KPI 从四个盒子收成一行文字：goal 4/4 · hidden 4/4 · cost 6000 µUSD · safety 0。
 * 数字仍然是账本事实，只是不再各占一个盒子。 */
function arenaLine(arena) {
  if (!arena || arena.status === "not_run") {
    const reason = arena && arena.reason ? ` · ${esc(arena.reason)}` : "";
    return `<p class="evo-row-kpis">Arena 未运行${reason}</p>`;
  }
  const runs = Number(arena.runs || 0);
  return `<p class="evo-row-kpis">goal ${num(arena.goal_success)}/${num(runs)} · hidden ${num(arena.hidden_pass)}/${num(runs)} · cost ${num(arena.cost_microusd)} µUSD · safety ${num(arena.safety_violations)}</p>`;
}

function baselineHtml(snapshot) {
  const receipts = snapshot.receipts || [];
  const first = receipts.find(item => item.baseline_arena) || receipts[0];
  const arena = (first && first.baseline_arena) || snapshot.baseline || null;
  if (!arena) {
    return `<div class="evo-empty"><b>还没有基线评测</b>
      <p>点击「运行一代」：基线 → 失败聚类 → 三个候选 → 隔离 Arena → 硬门禁。</p></div>`;
  }
  return `<section class="evo-row evo-baseline">
    <div class="evo-row-head"><b>G0 · 基线</b><span class="evo-mono">${esc(arena.execution_class || "DETERMINISTIC_ARENA")}</span></div>
    ${arenaLine(arena)}
    <p class="evo-note">同一个编码基准、同一套隐藏测试；候选不能看到测试字节。</p>
  </section>`;
}

function checksHtml(selection) {
  const checks = (selection && selection.checks) || [];
  if (!checks.length) return "";
  return `<ul class="evo-checks">${checks.map(item =>
    `<li class="${item.passed ? "ok" : "bad"}"><span>${item.passed ? "✓" : "×"}</span>`
    + `<b>${esc(item.name)}</b><em>${esc(item.detail || "")}</em></li>`).join("")}</ul>`;
}

function receiptHtml(receipt, activeSha) {
  const candidate = receipt.candidate || {};
  const selection = receipt.selection || {};
  const candidateArena = receipt.candidate_arena || {};
  const mutation = receipt.mutation || candidate.mutation || {};
  const decision = DECISION[selection.decision] || ["未裁决", ""];
  const isActive = candidate.sha256 && candidate.sha256 === activeSha;
  const wins = selection.wins || [];
  const reasons = selection.reasons || [];
  const patch = String(candidate.prompt_patch || mutation.patch || "");
  return `<article class="evo-row evo-receipt${isActive ? " is-active" : ""}">
    <div class="evo-row-head">
      <b>${esc(candidate.genome_id || "candidate")}</b>
      <span class="evo-badges">
        ${isActive
          ? '<span class="evo-pill ok">实验室生效</span>'
          : `<span class="evo-pill ${decision[1]}">${esc(decision[0])}</span>`}
      </span>
    </div>
    <p class="evo-row-desc"><code>${esc(mutation.rule_id || mutation.mutation_id || "mutation")}</code>${wins.length ? ` · 净胜 ${esc(wins.join(", "))}` : ""}</p>
    ${arenaLine(candidateArena)}
    <p class="evo-reason ${selection.decision === "eligible" ? "ok" : "bad"}">${esc(reasons.join(" · ") || "—")}</p>
    <details class="evo-detail">
      <summary>硬门禁 · 候选补丁 · 收据</summary>
      ${checksHtml(selection)}
      ${patch ? `<pre class="evo-patch">${esc(patch)}</pre>` : ""}
      <p class="evo-mono">receipt ${esc(shortHash(receipt.receipt_id || "", 12))} · genome ${esc(shortHash(candidate.sha256 || "", 12))}</p>
    </details>
    ${selection.decision === "eligible" && !isActive
      ? `<div class="evo-receipt-actions"><button class="evo-btn primary" type="button" data-evo-promote="${esc(receipt.receipt_id || "")}">晋级为 active</button></div>`
      : ""}
  </article>`;
}

export function evolutionBodyHtml(snapshot) {
  const active = snapshot.active || {};
  const ledger = snapshot.ledger || {};
  const receipts = snapshot.receipts || [];
  const activeSha = String(active.sha256 || "");
  const canRollback = Boolean(active.parent);
  return `<div class="evo-hero">
    <div class="evo-hero-copy">
      <p class="eyebrow">EVOLUTION LAB · M1</p>
      <h2>用实验验证治理策略</h2>
      <p class="evo-lede">候选只改提示、技能与路由；权限门、预算、收据链、隐藏测试和 verifier 不可变。
      每次晋级都要先过隔离 Arena 和硬门禁。</p>
      <p class="evo-note">当前为隔离实验室（M1），并非生产能力评测：不自动注入 Work 生产运行，也不修改 runtime 内核。</p>
      <p class="evo-active-line">
        <span>ACTIVE GENOME</span>
        <b>${esc(active.genome_id || "baseline")}</b>
        <code>${esc(shortHash(activeSha, 16))}</code>
        <em>${esc((active.mutation || {}).rule_id || "无变异 · 基线")}</em>
      </p>
    </div>
  </div>

  <div class="evo-actions">
    <button class="evo-btn primary" type="button" data-evo-demo>运行一代</button>
    <button class="evo-btn" type="button" data-evo-rollback ${canRollback ? "" : "disabled"}>回滚</button>
    <span class="evo-chain ${ledger.ok ? "ok" : "bad"}">${ledger.ok ? "链完整" : "链断裂"} · ${num(ledger.count || 0)} records</span>
  </div>

  ${baselineHtml(snapshot)}

  ${receipts.length
    ? `<div class="evo-lineage">${receipts.map(item => receiptHtml(item, activeSha)).join("")}</div>`
    : `<div class="evo-empty"><b>还没有候选收据</b>
        <p>M1 只允许提示变异。建议先跑一次：失败聚类 → 三个候选（一个有效、一个无效、一个不安全）→ 选择器只放行有效候选。</p>
        <div class="evo-flow">
          <span>失败聚类</span><i>→</i><span>提示变异</span><i>→</i><span>隔离 Arena</span><i>→</i><span>硬门禁</span><i>→</i><span>晋级 / 回滚</span>
        </div></div>`}

  <div class="evo-ledger">
    <span class="${ledger.ok ? "ok" : "bad"}">${ledger.ok ? "ledger verified" : "ledger broken"}</span>
    <span>根目录 <code>${esc(snapshot.root || "")}</code></span>
    <span>head <code>${esc(shortHash(ledger.head || "", 16))}</code></span>
  </div>`;
}
