/* Governance workbench projections: targets, summary, findings table, detail.
 *
 * Pure functions only. The server remains the fact source (bundle list +
 * bundle detail); this module decides how those facts are grouped and shown.
 */

import { esc, num } from "./format.js";
import { DISPOSITION_LABELS } from "./gov-cards.js";

const SEVERITY_LABEL = { high: "高", medium: "中", low: "低", unknown: "未知" };
const severityKey = value => ["high", "medium", "low"].includes(value) ? value : "unknown";
const SEVERITY_ORDER = { high: 0, medium: 1, low: 2 };

/* 治理区的交互面：治理台（对话/控制台）、常驻团队、进化台（候选 Genome 的
   隔离评测与晋级）。审计台不再是侧栏的一个面：缺陷调查改成治理对话右侧的
   分栏（宽屏并排、窄屏切换），由作业卡「查看结果」、审计记录与模型提案进入。
   独立 view=audit 仍然保留给深链（#/audit/<dir>），侧栏不再提供入口。 */
export function govSurfaceSwitchHtml(active = "dialog") {
  const button = (key, label, icon) => `<button class="gov-surface-btn${active === key ? " active" : ""}"
    type="button" role="tab" data-gov-mode="${key}" aria-selected="${active === key}"><span data-doodle="${icon}" aria-hidden="true"></span>${label}</button>`;
  return `<div class="gov-surface-switch" role="tablist" aria-label="治理台视图">${button("dialog", "治理台", "gauge")}${button("team", "团队", "users")}${button("evolution", "进化", "cube")}</div>`;
}

/* 左栏目标列表：一个 target 一行，只指向最近一次 bundle。
   多次审计用 runs 计数表达，不再把同一目标的原始 bundle 重复列在右侧。 */
export function govTargetsHtml(targets, selectedDir = "", query = "", state = "ready") {
  const all = targets || [];
  const q = String(query).trim().toLowerCase();
  const list = all.filter(item => [item.label,item.target,item.dir].some(v=>String(v||"").toLowerCase().includes(q)));
  if (state==="loading"&&!all.length) return '<p class="gov-target-list-empty" role="status">正在读取目标…</p>';
  if (state==="error"&&!all.length) return '<p class="gov-target-list-empty" role="status">目标读取失败，尚未确认目标记录。</p>';
  if (!list.length && q) return '<p class="gov-target-list-empty">没有匹配目标</p>';
  if (!list.length) {
    return `<div class="gov-target-list-empty">还没有审计目标<br><span>在上方输入路径开始第一次审计。</span></div>`;
  }
  return `<div class="gov-target-list-head"><span>审计目标</span><span>${num(list.length)}</span></div>
    <nav class="gov-target-list" aria-label="审计目标">${list.map(item => {
      const active = item.dir && item.dir === selectedDir ? " active" : "";
      const high = Number((item.severity || {}).high || 0);
      const meta = high ? `高${high} · ${num(item.findings)} 发现` : `${num(item.findings)} 发现`;
      const runs = Number(item.runs || 1) > 1 ? ` · ${num(item.runs)} 次` : "";
      const version = item.rulesetVersion ? ` · v${esc(item.rulesetVersion)}` : "";
      return `<button class="gov-target-item${active}" type="button" data-gov-target-dir="${esc(item.dir || "")}" title="${esc(item.target || item.dir || "")}" aria-pressed="${!!active}">
        <span class="gov-target-label">${esc(item.label || item.key || "审计目标")}</span>
        <span class="gov-target-meta">${esc(meta + runs + version)}</span>
      </button>`;
    }).join("")}</nav>`;
}

export function targetKey(entry) {
  return String((entry && (entry.target || entry.dir)) || "");
}

export function targetLabel(entry) {
  const target = targetKey(entry).replace(/[\\/]+$/, "");
  return target.split(/[\\/]/).filter(Boolean).pop() || target || "审计记录";
}

/* One row per target: latest run wins, older runs only increment the count. */
export function aggregateTargets(bundles) {
  const byKey = new Map();
  for (const entry of bundles || []) {
    const key = targetKey(entry);
    if (!key) continue;
    const current = byKey.get(key);
    if (!current) {
      byKey.set(key, {
        key,
        label: targetLabel(entry),
        target: String(entry.target || ""),
        dir: String(entry.dir || ""),
        auditId: String(entry.audit_id || entry.dir || ""),
        runs: 1,
        findings: Number(entry.findings || 0),
        severity: entry.severity || {},
        unhandled: Number(entry.unhandled || 0),
        regression: entry.regression || null,
        rulesetVersion: entry.ruleset_version || "",
        schemaVersion: entry.schema_version || "",
      });
      continue;
    }
    current.runs += 1;
    if (String(entry.dir || "") > current.dir) {
      Object.assign(current, {
        dir: String(entry.dir || ""),
        auditId: String(entry.audit_id || entry.dir || ""),
        findings: Number(entry.findings || 0),
        severity: entry.severity || {},
        unhandled: Number(entry.unhandled || 0),
        regression: entry.regression || null,
        rulesetVersion: entry.ruleset_version || "",
        schemaVersion: entry.schema_version || "",
      });
    }
  }
  // 目标之间按最近审计日期排；同一天再按 dir 兜底。直接比 dir 会把
  // 目标 slug 的首字母当成时间顺序（flowcredit 永远排在 evox 前面）。
  const day = value => {
    const match = /(\d{4}-\d{2}-\d{2})/.exec(String(value || ""));
    return match ? match[1] : "";
  };
  return [...byKey.values()].sort((a, b) => {
    const byDay = day(b.dir).localeCompare(day(a.dir));
    return byDay || String(b.dir).localeCompare(String(a.dir));
  });
}

function severityBadge(severity) {
  const key = severityKey(severity);
  return `<span class="gov-sev sev-${esc(key)}">${esc(SEVERITY_LABEL[key])}</span>`;
}

function dispositionLabel(value) {
  return value==="repaired"?"声明已修复":DISPOSITION_LABELS[value] || value || "未处置";
}

export function filterFindings(findings, view = {}) {
  const query = String(view.query || "").trim().toLowerCase();
  return (findings || []).filter(finding => {
    if (view.severity && view.severity !== "all" && severityKey(finding.severity) !== view.severity) return false;
    if (view.unhandled && finding.operator_disposition) return false;
    if (!query) return true;
    return [finding.finding_id, finding.category, finding.root_cause_group]
      .some(value => String(value || "").toLowerCase().includes(query));
  }).sort((a, b) => {
    const sa = SEVERITY_ORDER[a.severity] ?? 9;
    const sb = SEVERITY_ORDER[b.severity] ?? 9;
    if (sa !== sb) return sa - sb;
    return String(a.finding_id || "").localeCompare(String(b.finding_id || ""));
  });
}

export function govSummaryHtml({ dir = "", bundle = null, findings = [] } = {}) {
  if (!dir || !bundle) {
    return `<div class="gov-empty-state"><b>还没有审计记录</b><span>输入目标路径，发起第一次离线审计。</span></div>`;
  }
  const target = bundle.target || {};
  const sessionRef = (((bundle.sessions || [])[0] || {}).session_ref) || "未记录";
  const counts = { high: 0, medium: 0, low: 0, unknown: 0 };
  let unhandled = 0;
  for (const finding of findings) {
    const key = severityKey(finding.severity);
    counts[key] += 1;
    if (!finding.operator_disposition) unhandled += 1;
  }
  return `<section class="gov-target-head">
    <div class="gov-target-title">
      <p class="eyebrow">当前调查目标</p>
      <h2>${esc(targetLabel({ target: target.identity, dir }))}</h2>
      <p class="gov-target-path">${esc(target.identity || dir)}</p>
    </div>
    <div class="gov-target-actions">
      <button class="gov-wb-button" type="button" data-gov-redig="${esc(dir)}">重新挖洞</button>
      <button class="gov-wb-button quiet" type="button" data-gov-chain="${esc(dir)}">验证链</button>
      <button class="gov-wb-button quiet" type="button" data-gov-evidence-jump>查看证据 ↓</button>
    </div>
  </section>
  <p class="gov-scope-note">仅统计当前审计包的已登记发现；不代表完整安全结论。</p>
  <div class="gov-summary-line">
    <span class="gov-mono">${esc(bundle.audit_id || dir)}</span>
    <span>高 ${num(counts.high)} · 中 ${num(counts.medium)} · 低 ${num(counts.low)} · 未知 ${num(counts.unknown)} · 未处置 ${num(unhandled)}</span>
    <span class="gov-summary-session">会话 <code>${esc(sessionRef)}</code></span>
  </div>`;
}

/* 筛选条：严重度分段 + 只看未处置 + 搜索 + 计数。
 * 计数并进分段里（全部 3 · 高 1 · 中 1 …）——原来那排四个指标盒是仪表盘语言，
 * Kimi 把数字放在你正要点击的那一格上，不另开一排只读的大数字。 */
export function findingsToolbarHtml(view = {}, counts = {}) {
  const severity = view.severity || "all";
  const button = (key, label, value) =>
    `<button class="gov-filter${severity === key ? " active" : ""}" type="button" data-gov-sev="${key}" aria-pressed="${severity === key}">${label}${Number.isFinite(value) ? `<span class="gov-filter-count">${num(value)}</span>` : ""}</button>`;
  return `<div class="gov-findings-toolbar">
    <div class="gov-filters" role="group" aria-label="按严重度筛选">
      ${button("all", "全部", counts.total)}${button("high", "高", counts.high)}${button("medium", "中", counts.medium)}${button("low", "低", counts.low)}${button("unknown", "未知", counts.unknown)}
    </div>
    <label class="gov-unhandled"><input type="checkbox" data-gov-unhandled${view.unhandled ? " checked" : ""}> 只看未处置</label>
    <input class="gov-search" type="search" data-gov-search placeholder="搜索编号、类别、根因…" value="${esc(view.query || "")}" aria-label="搜索发现">
    <span class="gov-count" id="gov-findings-count">${num(counts.visible || 0)} / ${num(counts.total || 0)}</span>
  </div>`;
}

/* 发现列表：Kimi 式两行列表行——第一行是根因（你真正在读的那件事）+ 编号，
 * 第二行是类别 · 处置。原来那张六列表格把「根因」挤到第四列，横向对比的
 * 收益抵不过一次读完一条的代价；详情仍然在右侧分栏里给全。 */
export function findingsTableHtml(dir, findings, view = {}, selected = "") {
  const list = filterFindings(findings, view);
  if (!list.length) {
    return `<div class="gov-empty-state"><b>没有匹配的发现</b><span>调整筛选，或对该目标重新挖洞。未检出不等于安全。</span></div>`;
  }
  return `<div class="gov-findings-table" role="group" aria-label="审计发现">${list.map(finding => {
    const fid = String(finding.finding_id || "");
    const active = fid && fid === selected ? " active" : "";
    const disp = finding.operator_disposition ? dispositionLabel(finding.operator_disposition) : "未处置";
    return `<button class="gov-finding-row${active}" type="button" aria-pressed="${!!active}" data-gov-finding="${esc(fid)}">
      <span class="gov-finding-main">
        <span class="gov-finding-title-row">
          ${severityBadge(finding.severity)}
          <b class="gov-row-root">${esc(finding.root_cause_group || "未命名根因")}</b>
          <code class="gov-row-id">${esc(fid)}</code>
        </span>
        <span class="gov-finding-desc">${esc(finding.category || "未分类")} · <span class="gov-disp-pill${finding.operator_disposition ? " set" : ""}">${esc(disp)}</span></span>
      </span>
      <span class="gov-row-chev" aria-hidden="true">›</span>
    </button>`;
  }).join("")}</div>`;
}

export function findingDetailHtml(dir, finding, opts = {}) {
  if (!finding) {
    return `<div class="gov-detail-empty">选择一条发现，查看证据与处置。</div>`;
  }
  const fid = String(finding.finding_id || "");
  const options = ["", "accepted_risk", "false_positive_disputed", "wont_fix", "repaired"]
    .map(value => `<option value="${esc(value)}"${(finding.operator_disposition || "") === value ? " selected" : ""}>${esc(value==="repaired"?"声明已修复":DISPOSITION_LABELS[value] || value)}</option>`)
    .join("");
  const refs = (finding.poc_refs || []).map(ref => `<code>${esc(ref)}</code>`).join(" ");
  const fixBox = opts.repairable === false ? "" : `<details class="gov-fix-box"
      data-dir="${esc(dir)}" data-finding="${esc(fid)}">
      <summary>修复补丁 <span class="dim">（隔离验证，批准后才应用）</span></summary>
      <button type="button" class="gov-wb-button quiet" data-fix-history>查看此发现的修复记录</button>
      <div data-fix-list aria-live="polite"></div>
      <div class="gov-fix-delegate">
        <label class="gov-fix-verify">
          <span>缺陷验证命令（基线应失败，候选应通过；脚本须在宿主可信根内）</span>
          <input class="gov-fix-verification" type="text" spellcheck="false"
            placeholder="python3 /host/verifiers/verify.py" aria-label="修复验证命令">
        </label>
        <label class="gov-fix-verify">
          <span>回归命令（基线/候选都应通过）</span>
          <input class="gov-fix-regression" type="text" spellcheck="false"
            placeholder="python3 regression.py" aria-label="回归验证命令">
        </label>
        <label class="gov-fix-verify">
          <span>负对照命令（防止掩盖症状）</span>
          <input class="gov-fix-negative" type="text" spellcheck="false"
            placeholder="python3 negative.py" aria-label="负对照命令">
        </label>
        <label class="gov-fix-verify">
          <span>基线应观察到的现象（可选；用于无源码定位时绑定缺陷）</span>
          <input class="gov-fix-signal" type="text" spellcheck="false"
            placeholder="add(2, 3) = -1" aria-label="基线观察现象">
        </label>
        <label class="gov-fix-confirm">
          <input type="checkbox" class="gov-fix-confirmed">
          <span>我确认上面的命令复现的就是这条 finding</span>
        </label>
        <button class="gov-wb-button quiet" type="button" data-gov-fix-delegate>派 Work 修复</button>
      </div>
      <div class="gov-fix-or">或粘贴由外部 agent 产出的 unified diff：</div>
      <textarea class="gov-fix-patch" rows="6" spellcheck="false"
        placeholder="diff --git a/file b/file&#10;--- a/file&#10;+++ b/file&#10;@@ ..."></textarea>
      <div class="gov-fix-actions">
        <button class="gov-wb-button strong" type="button" data-gov-fix-submit>验证补丁</button>
      </div>
      <div class="gov-fix-result" aria-live="polite"></div>
    </details>`;
  return `<aside class="gov-detail-card" aria-label="发现详情">
    <header class="gov-detail-head">
      <div>${severityBadge(finding.severity)} <code>${esc(fid)}</code></div>
      <button class="gov-detail-close" type="button" data-gov-detail-close aria-label="关闭详情">×</button>
    </header>
    <div class="gov-detail-kicker">${esc(finding.category || "")}</div>
    <h3>${esc(finding.root_cause_group || "未命名根因")}</h3>
    <p class="gov-detail-note">${esc(finding.root_cause_note || "根因说明未记录。请结合独立证据审查。")}</p>
    <div class="gov-detail-section">
      <span class="gov-detail-label">证据引用</span>
      <div class="gov-detail-refs">${refs || '<span class="dim">无 PoC 引用</span>'}</div>
    </div>
    <div class="gov-detail-section">
      <span class="gov-detail-label">操作员处置</span><p class="gov-disposition-note">选择后立即记录处置；处置声明不等同于独立修复验收。</p>
      <select class="gov-disp" aria-label="操作员处置" data-dir="${esc(dir)}" data-finding="${esc(fid)}">${options}</select>
      <span class="gov-disp-status" aria-live="polite"></span>
    </div>
    ${fixBox}
    <div class="gov-detail-actions">
      ${opts.repairable === false ? "" : `<button class="gov-wb-button strong" type="button" data-gov-repair="${esc(fid)}" data-dir="${esc(dir)}">派 agent 修复</button>`}
      <button class="gov-wb-button quiet" type="button" data-gov-evidence-jump>展开证据 ↓</button>
    </div>
  </aside>`;
}