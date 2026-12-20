"use strict";

import { esc, num } from "./format.js";

/* User-goal verdict rendered from the host goal gate. It never invents a
   deliverable: every row comes from goal.required / goal.missing / goal.artifacts
   written by the runtime after a host probe. */

export function legacyVideo(item) {
  return item?.status === "verified" && (item.kind || item.evidence?.kind) === "video"
    && !(item.evidence?.probe === "host-video-frames" && item.evidence?.video?.sampledFrames >= 2);
}

function itemDetail(item) {
  const evidence = item.evidence || {};
  if (item.status === "verified") {
    const parts = [];
    if (evidence.path) parts.push(evidence.path);
    if (evidence.bytes !== undefined && evidence.bytes !== null) parts.push(`${num(evidence.bytes)} B`);
    if (evidence.format) parts.push(evidence.format);
    if (evidence.video?.sampledFrames) parts.push(`抽检 ${num(evidence.video.sampledFrames)} 帧`);
    return parts.join(" · ");
  }
  return [item.path || evidence.path, item.reason].filter(Boolean).join(" · ");
}

/* The host's user-goal verdict, narrowed by the historical-video caveat: a
   legacy video item was never frame-verified, so it cannot pass today. */
export function goalSatisfied(goal) {
  if (!goal || typeof goal !== "object" || goal.satisfied !== true) return false;
  const required = Array.isArray(goal.required) ? goal.required : [];
  return !required.some(legacyVideo);
}

export function goalStatusHtml(goal, { compact = false } = {}) {
  if (!goal || typeof goal !== "object") return "";

  const required = Array.isArray(goal.required) ? goal.required : [];
  const legacy = required.some(legacyVideo);
  const satisfied = goalSatisfied(goal);
  const artifacts = Array.isArray(goal.artifacts) ? goal.artifacts : [];
  const verifiedPaths = new Set(
    required
      .map(item => (item && item.evidence && item.evidence.path) || "")
      .filter(Boolean),
  );
  const partials = artifacts
    .filter(item => item && item.path && !verifiedPaths.has(String(item.path)))
    .slice(0, compact ? 4 : 8);
  const rows = required.map(item => {
    const source = item && typeof item === "object" ? item : {};
    const status = legacyVideo(source) ? "legacy" : String(source.status || "missing");
    const verified = status === "verified";
    const delegated = status === "delegated";
    const tone = verified || delegated ? "ok" : "missing";
    const mark = verified ? "✓" : delegated ? "·" : "!";
    const label = source.label || source.kind || "交付物";
    const state = status === "legacy" ? "画面未验证"
      : verified ? (source.kind === "video" ? "抽帧通过" : "已验证")
      : delegated ? "专项验收" : status === "unverified" ? "未通过" : "缺少";
    const detail = itemDetail(source);
    return `<li class="goal-item ${tone}" data-goal-item="${esc(source.kind || "")}" data-goal-item-status="${esc(status)}">
      <span class="goal-mark" aria-hidden="true">${mark}</span>
      <span class="goal-copy"><b>${esc(label)}</b>${detail ? `<code>${esc(detail)}</code>` : ""}</span>
      <span class="goal-state">${esc(state)}</span>
    </li>`;
  }).join("");
  const partialHtml = partials.length
    ? `<div class="goal-partials" data-goal-partials><span class="goal-partials-label">已有产物（未作为最终交付物）</span>${partials.map(item =>
      `<span class="goal-partial"><code>${esc(String(item.path || ""))}</code><span>${item.bytes === undefined || item.bytes === null ? "" : `${num(item.bytes)} B`}</span></span>`
    ).join("")}</div>`
    : "";
  const verdict = legacy ? "历史记录 · 未验证视频画面"
    : satisfied ? "已通过宿主校验" : "尚未满足";
  return `<div class="goal-status ${satisfied ? "ok" : "missing"}" data-goal-status="${satisfied ? "verified" : "incomplete"}">
    <div class="goal-status-head">
      <span class="goal-status-kicker">用户目标</span>
      <span class="goal-verdict">${esc(verdict)}</span>
    </div>
    ${goal.statement ? `<p class="goal-statement">${esc(String(goal.statement))}</p>` : ""}
    ${rows ? `<ul class="goal-list">${rows}</ul>` : ""}
    ${partialHtml}
  </div>`;
}
