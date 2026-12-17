import { integrityState } from "../core/gov-integrity.js";
/* 审计台（发现账本）的纯渲染层 + 数据接线。

   四条 UI 原则在这里落地（与 mockup 一致）：
   1. UI 不显示强于链上证据的状态——徽章只看 poc-evidence 的 outcome；
   2. 证据优先于叙述——发现行展开即证据链，不写形容词；
   3. 执行者可见——actor 徽章（host/triage/operator）随事件渲染；
   4. 目标能力清单前置——每个发现展示声明过的能力边界。

   与 app.js 的关系：这是独立模块、独立页面（audit.html），不向 god file
   添加一行。纯函数（mapOutcome / outcomeBadge / groupFindings /
   summarizeBundle / renderBundle / render* 系列）全部导出，node --test
   直接覆盖；init() 只做 fetch 与事件接线。 */

import { esc } from "../core/format.js";
import { auditHashTarget } from "../core/work-surface.js?v=2";
import { DISPOSITION_LABELS } from "../core/gov-cards.js";

const OUTCOME_MAP = {
  finding: { label: "已验证", tone: "ok" },
  not_reproduced: { label: "未复现(保留)", tone: "dim" },
  invalid_poc: { label: "证据无效", tone: "bad" },
  not_vulnerable_under_scope: { label: "范围内不成立", tone: "dim" },
  // renderBundle 内部哨兵:finding 引用的 poc 证据读取失败/不存在。
  __evidence_missing__: { label: "证据缺失", tone: "bad" },
};

// 操作员处置的单一标签来源已迁 core/gov-cards.js（治理台是第三个消费方）；
// 这里转发导出，审计台下拉与判断记录页的旧导入路径不变。
export { DISPOSITION_LABELS } from "../core/gov-cards.js";

// 严重度只影响阅读层级：critical/high 同档，medium 次之，low/info 退后。
const SEVERITY_LABELS = {
  critical: "高",
  high: "高",
  medium: "中",
  low: "低",
  info: "信息",
};

function severityLabel(severity) {
  const key = String(severity || "").toLowerCase();
  return SEVERITY_LABELS[key] || String(severity || "—");
}

function severityKey(severity) {
  return String(severity || "").toLowerCase();
}

// 统一壳的审计 surface 外壳:bundle 列表 + 详情双栏,由 app.js 的
// 统一壳的审计 surface 外壳:详情为主区,发现账本收进右上角的证据侧栏
// (rail,双形态:宽屏停靠/窄屏浮层;由 renderAudit 自动展开)。
// init() 会把账本宿主建进 rail-body——rail 在 #main 之外,页面重绘不销毁。
// 独立 audit.html 已退役,这个 id 只在这里出现一次。
export function auditShellHtml() {
  return `<div class="at-wrap">
    <main class="at-main" id="at-main">
      <div class="at-none dim">从右侧「发现账本」选择一次审计，查看它的发现与证据。</div>
    </main>
  </div>`;
}

export function mapOutcome(outcome) {
  return OUTCOME_MAP[outcome] || { label: outcome || "未知", tone: "dim" };
}

export function groupFindings(findings) {
  const groups = new Map();
  for (const finding of findings || []) {
    const key = finding.root_cause_group || finding.finding_id;
    if (!groups.has(key)) groups.set(key, []);
    groups.get(key).push(finding);
  }
  return [...groups.entries()].map(([group, items]) => ({ group, items }));
}

export function summarizeBundle(bundle) {
  const target = bundle.target || {};
  const toolchain = bundle.toolchain || {};
  const artifact = target.artifact_sha256 || "";
  return {
    auditId: bundle.audit_id || "—",
    target: target.identity || "—",
    manifest: (target.manifest_sha256 || "").slice(0, 16) + "…",
    artifact: artifact ? artifact.slice(0, 16) + "…" : "—",
    findings: (bundle.findings || []).length,
    evidence: (bundle.poc_evidence_refs || []).length,
    reaEvidence: (bundle.rea_evidence_refs || []).length,
    reaVersion: (toolchain.rea || {}).version || "—",
    ruleset: toolchain.ruleset_version || "—",
    uncovered: (bundle.uncovered_surfaces || []).length,
  };
}

export function outcomeBadge(outcome) {
  const mapped = mapOutcome(outcome);
  return `<span class="at-badge at-${mapped.tone}">${esc(mapped.label)}</span>`;
}

// 保留旧导出：账本主体已不再渲染 actor 徽章，但测试与其他 surface 仍按这个
// 契约导入；删除会让模块加载整体失败。
export function actorBadge(actor) {
  if (!actor) return "";
  const known = ["host", "triage", "analyst", "operator"];
  const name = String(actor);
  const cls = known.includes(name) ? name : "operator";
  return `<span class="at-actor at-actor-${cls}">${esc(name)}</span>`;
}

export function capabilityChips(capabilities) {
  return (capabilities || []).map((cap) => {
    const granted = cap.granted !== false;
    return `<span class="at-cap ${granted ? "" : "at-cap-deny"}">`
      + `${esc(cap.kind || "?")}·${esc(cap.scope || "")}</span>`;
  }).join("");
}

export function bundleItemHtml(entry, selected) {
  const sel = selected ? " at-sel" : "";
  const sev = entry.severity || {};
  const high = Number(sev.critical || 0) + Number(sev.high || 0);
  const medium = Number(sev.medium || 0);
  const low = Number(sev.low || 0) + Number(sev.info || 0);
  const sevChip = high || medium || low
    ? `<span class="at-bsev" title="高 ${high} · 中 ${medium} · 低 ${low}">`
      + (high ? `<b class="h">${esc(String(high))}</b>` : "")
      + (medium ? `<b class="m">${esc(String(medium))}</b>` : "")
      + (low ? `<b class="l">${esc(String(low))}</b>` : "")
      + "</span>"
    : "";
  const meta = [`${esc(String(entry.findings ?? 0))} 项发现`];
  if (entry.unhandled) meta.push(`${esc(String(entry.unhandled))} 项未处置`);
  meta.push(`${esc(String(entry.evidence ?? 0))} 条证据`);
  const detail = [
    entry.ruleset_version ? `规则集 v${entry.ruleset_version}` : "",
    entry.rea_evidence ? `${entry.rea_evidence} 条 REA 证据` : "",
  ].filter(Boolean).join(" · ");
  return `<button class="at-bitem${sel}" data-dir="${esc(entry.dir)}" title="${esc(detail || entry.audit_id || entry.dir)}">`
    + `<span class="at-brow"><span class="at-bid">${esc(entry.audit_id || entry.dir)}</span>${sevChip}</span>`
    + `<span class="at-bmeta">${meta.join(" · ")}</span>`
    + `</button>`;
}

export function renderGoDeps(facts) {
  const goOp = ((facts || {}).operations || {}).inspect_go_binary;
  const deps = goOp && goOp.facts && Array.isArray(goOp.facts.dependencies) ? goOp.facts.dependencies : [];
  if (!deps.length) return "";
  const rows = deps.map((dep) => {
    const pre = dep.prerelease ? ' <span class="at-badge at-warn">pre-release</span>' : "";
    return `<tr><td class="at-mono">${esc(dep.path || "—")}</td><td class="at-mono">${esc(dep.version || "—")}</td><td>${pre}</td></tr>`;
  }).join("");
  return `<details class="at-expand"><summary>Go 依赖表 (${deps.length})</summary>
    <table class="at-table"><thead><tr><th>path</th><th>version</th><th></th></tr></thead><tbody>${rows}</tbody></table>
  </details>`;
}

export function renderEntitlementDiff(facts) {
  const host = (facts || {}).host || {};
  const entitlements = Array.isArray(host.entitlements) ? host.entitlements : [];
  const declared = Array.isArray(host.declared_features) ? host.declared_features : [];
  if (!entitlements.length && !declared.length) return "";
  const allKeys = [...new Set([...entitlements, ...declared])].sort();
  const rows = allKeys.map((key) => {
    const hasEnt = entitlements.includes(key);
    const hasDecl = declared.includes(key);
    const status = hasEnt && hasDecl
      ? '<span class="at-badge at-ok">declared</span>'
      : hasEnt ? '<span class="at-badge at-bad">undeclared</span>'
      : '<span class="at-badge at-dim">declared only</span>';
    return `<tr><td class="at-mono">${esc(key)}</td><td>${status}</td></tr>`;
  }).join("");
  return `<details class="at-expand"><summary>Entitlements 对照表 (${entitlements.length} observed / ${declared.length} declared)</summary>
    <table class="at-table"><thead><tr><th>key</th><th>status</th></tr></thead><tbody>${rows}</tbody></table>
  </details>`;
}

export function renderSidecarDetail(facts) {
  const sidecars = ((facts || {}).host || {}).sidecars;
  if (!Array.isArray(sidecars) || !sidecars.length) return "";
  const rows = sidecars.map((s) => {
    const flags = [];
    if ((s.listener_without_auth || []).length) flags.push(`<span class="at-badge at-bad">未授权 listener ×${s.listener_without_auth.length}</span>`);
    if ((s.secret_like || []).length) flags.push(`<span class="at-badge at-warn">secret-like ×${s.secret_like.length}</span>`);
    if ((s.npm_install || []).length) flags.push(`<span class="at-badge at-warn">npm ×${s.npm_install.length}</span>`);
    if ((s.dangerous_calls || []).length) flags.push(`<span class="at-badge at-dim">dangerous_calls ×${s.dangerous_calls.length}</span>`);
    const flagHtml = flags.length ? flags.join(" ") : '<span class="at-badge at-ok">clean</span>';
    return `<tr><td>${esc(s.name)}</td><td>${esc(String(s.source_files ?? 0))} src / ${esc(String(s.test_files ?? 0))} test</td><td>${flagHtml}</td><td>${s.runtime_bundled ? "runtime bundled" : "—"}</td></tr>`;
  }).join("");
  return `<details class="at-expand"><summary>Sidecar 详情 (${sidecars.length})</summary>
    <table class="at-table"><thead><tr><th>name</th><th>files</th><th>flags</th><th>runtime</th></tr></thead><tbody>${rows}</tbody></table>
  </details>`;
}

export function renderReaFacts(facts) {
  if (!facts || typeof facts !== "object") return "";
  const target = facts.target || {};
  const host = facts.host || {};
  const operations = Object.entries(facts.operations || {});
  const entitlements = Array.isArray(host.entitlements) ? host.entitlements : [];
  const declared = Array.isArray(host.declared_features) ? host.declared_features : [];
  const extra = entitlements.filter((item) => !declared.includes(item));
  const sidecars = Array.isArray(host.sidecars) ? host.sidecars : [];
  const validation = host.library_validation || null;
  const validationVerdict = validation ? ({
    not_applicable: "不适用",
    no_static_justification: "静态加载链未发现必要性",
    requires_review: "存在需复核的加载路径",
    unknown: "存在未解析的加载路径",
  }[validation.verdict] || validation.verdict) : "";
  const validationRow = validation && validation.status === "observed"
    ? `<div class="at-kv"><span class="k">library validation</span><span class="v">`
      + `team ${esc(validation.main_team_id || "—")} · loaded ${esc(String(validation.loaded_count ?? 0))}`
      + ` · system ${esc(String(validation.system_count ?? 0))}`
      + ` · non-team ${esc(String((validation.non_team_signed || []).length))}`
      + ` · unresolved ${esc(String((validation.unresolved || []).length))}`
      + ` · ${esc(validationVerdict)}</span></div>`
    : "";
  const sidecarRows = sidecars.map((sidecar) => {
    const flags = [];
    if ((sidecar.listener_without_auth || []).length) {
      flags.push(`未授权 listener ${(sidecar.listener_without_auth || []).length}`);
    }
    if ((sidecar.secret_like || []).length) {
      flags.push(`secret-like ${(sidecar.secret_like || []).length}`);
    }
    if ((sidecar.npm_install || []).length) {
      flags.push(`npm install/exec ${(sidecar.npm_install || []).length}`);
    }
    const summary = `${sidecar.source_files || 0} source · ${sidecar.test_files || 0} test`
      + (flags.length ? ` · ${flags.join(" · ")}` : "");
    return `<div class="at-rea-op">
      <span class="at-mono">${esc(sidecar.name || "?")}</span>
      <span class="at-rea-bits">${esc(summary)}</span>
    </div>`;
  }).join("");
  const opRows = operations.map(([name, op]) => {
    const value = (op || {}).facts || {};
    const bits = [];
    if (value.go_version) bits.push(`Go ${value.go_version}`);
    if ((value.module || {}).path) bits.push(value.module.path);
    if (Array.isArray(value.dependencies)) bits.push(`${value.dependencies.length} deps`);
    if (typeof value.entry_count === "number") bits.push(`${value.entry_count} entries`);
    if ((value.statistics || {}).relevant_files != null) {
      bits.push(`${value.statistics.relevant_files} files`);
    }
    return `<div class="at-rea-op">
      <span class="at-mono">${esc(name)}</span>
      <span class="at-mono dim">${esc((op || {}).evidence_id || "")}</span>
      <span class="at-rea-bits">${esc(bits.join(" · ") || "—")}</span>
    </div>`;
  }).join("");
  const extras = extra.length
    ? `<div class="at-rea-extra">未声明 entitlement: ${extra.map((item) => `<code>${esc(item)}</code>`).join(" ")}</div>`
    : `<div class="at-rea-ok">entitlements 均在声明范围内</div>`;
  return `<details class="at-rea-facts at-secondary">
    <summary class="at-secondary-summary"><span>REA 事实</span><span class="at-secondary-hint">${operations.length} 项操作</span></summary>
    <div class="at-secondary-body">
      <div class="at-kv"><span class="k">artifact</span><span class="v mono">${esc(target.artifact_sha256 || "—")}</span></div>
      <div class="at-kv"><span class="k">operations</span><span class="v">${esc(operations.map(([name]) => name).join(", ") || "—")}</span></div>
      ${opRows}
      <div class="at-kv"><span class="k">entitlements</span><span class="v">${esc(entitlements.join(", ") || "—")}</span></div>
      <div class="at-kv"><span class="k">declared</span><span class="v">${esc(declared.join(", ") || "—")}</span></div>
      ${extras}
      ${validationRow}
      ${sidecarRows ? `<div class="at-kv"><span class="k">sidecars</span><span class="v">${esc(sidecars.map((item) => item.name || "?").join(", "))}</span></div>${sidecarRows}` : ""}
      ${renderGoDeps(facts)}
      ${renderEntitlementDiff(facts)}
      ${renderSidecarDetail(facts)}
    </div>
  </details>`;
}

export function renderReaEvidence(bundle, dir = "") {
  const refs = bundle.rea_evidence_refs || [];
  if (!refs.length) return "";
  const rows = refs.map((ref) => {
    const filename = String(ref.path || "").split("/").pop();
    if (!filename) {
      // ref 缺 path 时无法构造合法 URL——如实显示而不是生成死链。
      return `<li>${esc(ref.operation || "?")} <span class="at-mono dim">路径缺失</span></li>`;
    }
    const href = `/api/audit/rea/${encodeURIComponent(dir)}/${encodeURIComponent(filename)}`;
    return `<li><a href="${esc(href)}" target="_blank" rel="noopener">${esc(ref.operation || filename)}</a>`
      + ` <span class="at-mono dim">${esc(String(ref.evidence_id || "").slice(0, 18))}…</span></li>`;
  }).join("");
  return `<details class="at-rea at-secondary"><summary class="at-secondary-summary"><span>REA 证据</span><span class="at-secondary-hint">${refs.length} 条</span></summary><div class="at-secondary-body"><ul class="at-rea-list">${rows}</ul></div></details>`;
}

export function renderUncovered(bundle) {
  const items = bundle.uncovered_surfaces || [];
  if (!items.length) return "";
  const rows = items.map((item) => `<li><strong>${esc(item.surface || "?")}</strong>`
    + ` <span class="dim">${esc(item.reason || "")}</span></li>`).join("");
  return `<details class="at-uncovered at-secondary"><summary class="at-secondary-summary"><span>未覆盖面</span><span class="at-secondary-hint">${items.length} 项</span></summary><div class="at-secondary-body"><ul>${rows}</ul></div></details>`;
}

export function renderExternalTools(bundle) {
  const tools = bundle.external_tools;
  if (!Array.isArray(tools) || !tools.length) return "";
  const rows = tools.map((tool) => {
    const status = tool.status || "?";
    const tone = status === "executed" ? "ok" : status === "error" ? "bad" : "dim";
    const count = Number(tool.findings_count || 0);
    const version = tool.version ? ` · v${esc(tool.version)}` : "";
    const reason = tool.reason ? ` <span class="dim">${esc(tool.reason)}</span>` : "";
    const findings = Array.isArray(tool.findings) && tool.findings.length
      ? `<div class="at-mono dim">${tool.findings.slice(0, 3).map((item) =>
          esc(item.file || item.audit || item.rule || JSON.stringify(item))).join(" · ")}</div>`
      : "";
    return `<li><strong>${esc(tool.tool || "?")}</strong> `
      + `<span class="at-badge at-${tone}">${esc(status)}</span>`
      + ` <span class="dim">${count} 条信号</span>${version}${reason}${findings}</li>`;
  }).join("");
  return `<details class="at-external at-secondary">
    <summary class="at-secondary-summary"><span>外部工具信号</span><span class="at-secondary-hint">${tools.length} 个工具</span></summary>
    <div class="at-secondary-body">
      <ul>${rows}</ul>
      <div class="dim">外部工具输出是第二证据面，不自动晋升为 finding；晋升仍需本系统 POC 与宿主 oracle。</div>
    </div>
  </details>`;
}

export function renderCoverage(bundle) {
  const coverage = bundle.coverage;
  if (!coverage || !Array.isArray(coverage.rules) || !coverage.rules.length) return "";
  const executed = coverage.rules.filter((rule) => rule.status === "executed").length;
  const pending = coverage.rules.filter((rule) => rule.status !== "executed");
  const rows = pending.slice(0, 40).map((rule) =>
    `<li><strong>${esc(rule.rule_id || "?")}</strong>`
    + ` <span class="at-mono dim">${esc(rule.status || "?")}</span>`
    + ` <span class="dim">${esc(rule.reason || "")}</span></li>`
  ).join("");
  const more = pending.length > 40 ? `<div class="dim">… +${pending.length - 40}</div>` : "";
  return `<details class="at-coverage at-secondary">
    <summary class="at-secondary-summary"><span>规则覆盖</span><span class="at-secondary-hint">${executed}/${coverage.rules.length} 已执行</span></summary>
    <div class="at-secondary-body">
      ${pending.length ? `<ul>${rows}</ul>${more}` : '<div class="dim">本次所有 active 规则均已执行</div>'}
    </div>
  </details>`;
}

export function renderAuthorization(bundle) {
  const auth = bundle.authorization || {};
  const target = bundle.target || {};
  const toolchain = bundle.toolchain || {};
  const rea = toolchain.rea || {};
  const rows = [
    ["operator", auth.operator || "—"],
    ["scope", auth.scope || "—"],
    ["granted_at", auth.granted_at || "—"],
  ];
  if (auth.time_window) rows.push(["time_window", auth.time_window]);
  const targetRows = [
    ["identity", target.identity || "—"],
    ["version", target.version || "—"],
    ["manifest_sha256", (target.manifest_sha256 || "").slice(0, 16) + "…"],
  ];
  if (target.artifact_sha256) {
    targetRows.push(["artifact_sha256", target.artifact_sha256.slice(0, 16) + "…"]);
  }
  if (target.profile) targetRows.push(["profile", target.profile]);
  const kv = (rows) => rows.map(([k, v]) =>
    `<div class="at-kv"><span class="k">${esc(k)}</span><span class="v">${esc(v)}</span></div>`
  ).join("");
  const reaRows = [];
  if (rea.version) reaRows.push(["REA version", rea.version]);
  if (rea.facts_schema) reaRows.push(["facts schema", rea.facts_schema]);
  if (toolchain.ruleset_version) reaRows.push(["ruleset", "v" + toolchain.ruleset_version]);
  if (toolchain.replayer) reaRows.push(["replayer", toolchain.replayer]);
  return `<details class="at-auth at-secondary">
    <summary class="at-secondary-summary"><span>授权与范围</span><span class="at-secondary-hint">操作员、目标与工具链</span></summary>
    <div class="at-secondary-body">
      <div class="at-kv-grid">${kv(rows)}</div>
      <div class="at-auth-target">
        <h3>目标</h3>
        <div class="at-kv-grid">${kv(targetRows)}</div>
      </div>
      ${reaRows.length ? `<div class="at-auth-toolchain">
        <h3>工具链</h3>
        <div class="at-kv-grid">${kv(reaRows)}</div>
      </div>` : ""}
    </div>
  </details>`;
}

export function renderDisposition(finding, dir) {
  const current = finding.operator_disposition || "";
  const options = ["", "accepted_risk", "false_positive_disputed", "wont_fix", "repaired"]
    .map((value) => {
      const selected = value === current ? " selected" : "";
      return `<option value="${esc(value)}"${selected}>${esc(DISPOSITION_LABELS[value] || value)}</option>`;
    })
    .join("");
  return `<div class="at-disp" data-finding="${esc(finding.finding_id || "")}" data-dir="${esc(dir)}">
    <label class="at-disp-label">操作员处置</label>
    <select class="at-disp-select" aria-label="操作员处置：${esc(finding.finding_id || "未知发现")}" data-finding="${esc(finding.finding_id || "")}">
      ${options}
    </select>
  </div>`;
}

export function findingEvidenceHtml(finding, records = [], dir = "") {
  if (!finding) return "";
  const byId = new Map((records || []).map((record) => [record.poc_id, record]));
  const refs = (finding.poc_refs || []).filter(Boolean);
  if (!refs.length) {
    return `<div class="gov-finding-evidence"><p class="dim">该发现没有 PoC 证据引用。</p></div>`;
  }
  const rows = refs.map((ref) => {
    const record = byId.get(ref);
    const replay = (record || {}).replay || {};
    const outcome = record ? (replay.outcome || "finding") : "__evidence_missing__";
    const runs = replay.runs;
    const runsText = typeof runs === "string" ? runs : JSON.stringify(runs || {});
    return `<details class="at-fevidence gov-fevidence">
      <summary class="at-frow">
        <span class="at-ftitle">${esc(ref)}</span>
        ${outcomeBadge(outcome)}
        <span class="grow"></span>
        <span class="at-mono dim">${esc(String((record || {}).rule_id || "").slice(0, 40))}</span>
      </summary>
      <div class="at-fdetail">
        <div class="at-kv"><span class="k">oracle</span><span class="v">${esc(record && record.oracle ? record.oracle.spec || "—" : "—")}</span></div>
        <div class="at-kv"><span class="k">负对照</span><span class="v">${esc(record && record.negative_control ? record.negative_control.result || "—" : "—")}</span></div>
        ${record && record.notes ? `<div class="at-kv"><span class="k">证据摘要</span><span class="v">${esc(String(record.notes).slice(0, 600))}</span></div>` : ""}
        <div class="at-kv"><span class="k">重放</span><span class="v">${esc(runsText)} · 阈值 ${esc(replay.threshold || "—")}</span></div>
        <div class="at-caps">${capabilityChips(record ? (record.capability_manifest || {}).declared : undefined)}</div>
        <div class="at-kv"><span class="k">记录</span><span class="v mono">${esc(ref)}</span></div>
      </div>
    </details>`;
  }).join("");
  return `<div class="gov-finding-evidence" data-gov-evidence-for="${esc(finding.finding_id || "")}">
    <div class="gov-evidence-head"><span>PoC 证据</span><span>${refs.length} 条</span></div>
    ${rows}
  </div>`;
}

export function renderChain(chain) {
  if (!chain || typeof chain !== "object") return "";
  const events=Array.isArray(chain.events)?chain.events:[];
  const state=integrityState(chain);
  const status='<span class="at-badge at-'+state.tone+'">'+esc(state.text)+'</span>'+
    (state.tone==="bad"&&chain.tamper?' <span class="at-mono dim">'+esc(String(chain.tamper).slice(0,120))+'</span>':"");
  const rows = events.map((event) => {
    const detail = event.payload && typeof event.payload === "object"
      ? Object.entries(event.payload)
          .filter(([k]) => k !== "body_hash")
          .map(([k, v]) => `<span class="at-chain-k">${esc(k)}</span> ${esc(typeof v === "string" ? v.slice(0, 120) : JSON.stringify(v).slice(0, 120))}`)
          .join(" · ")
      : "";
    return `<div class="at-chain-ev">
      <span class="at-chain-seq">${esc(String(event.sequence))}</span>
      <span class="at-chain-type">${esc(event.type)}</span>
      <span class="at-chain-detail">${detail}</span>
      <span class="at-chain-hash at-mono dim">${esc(String(event.hash || "").slice(0, 12))}…</span>
    </div>`;
  }).join("");
  return `<details class="at-chain at-secondary">
    <summary class="at-secondary-summary"><span>签名链</span><span class="at-chain-status">${status}<span class="at-secondary-hint">${events.length} events</span></span></summary>
    <div class="at-secondary-body"><div class="at-chain-list">${rows}</div></div>
  </details>`;
}

export function renderSpecGap(report) {
  if (!report || typeof report !== "object") return "";
  const judgments = report.judgments || [];
  if (!judgments.length) return "";
  const conforms = judgments.filter((j) => j.verdict === "conforms");
  const undetermined = judgments.filter((j) => j.verdict === "undetermined");
  const rows = judgments.map((j) => {
    const tone = j.verdict === "conforms" ? "ok" : "dim";
    const badge = `<span class="at-badge at-${tone}">${esc(j.verdict)}</span>`;
    const detail = j.verdict === "conforms"
      ? (j.basis ? `<span class="dim">${esc((j.basis.doc_refs || []).join(", "))}</span>` : "")
      : (j.missing_spec ? `<span class="dim">${esc(j.missing_spec.question || "")}</span>` : "");
    return `<div class="at-sg-row">
      <span class="at-mono">${esc(j.judgment_id)}</span>
      <span class="at-sg-subject">${esc(j.subject)}</span>
      ${badge}
      <span class="at-sg-detail">${detail}</span>
    </div>`;
  }).join("");
  return `<details class="at-sg at-secondary">
    <summary class="at-secondary-summary"><span>Spec-gap report</span><span class="at-secondary-hint">${conforms.length} conforms${undetermined.length ? ` · ${undetermined.length} undetermined` : ""}</span></summary>
    <div class="at-secondary-body"><div class="at-sg-list">${rows}</div></div>
  </details>`;
}

export function renderRegression(reg) {
  if (!reg || typeof reg !== "object") return "";
  const has = (key) => Array.isArray(reg[key]) && reg[key].length > 0;
  if (!has("known") && !has("new") && !has("fixed") && !has("not_detected") && !has("unverified") && !has("regressed")) return "";
  const badge = (label, tone) => `<span class="at-badge at-${tone}">${esc(label)}</span>`;
  const fp = (f) => {
    const value = f.fingerprint || f.semantic_fingerprint;
    return value ? `<span class="at-mono dim">fp:${esc(String(value).slice(0, 8))}</span>` : "";
  };
  const section = (key, label, tone) => {
    if (!has(key)) return "";
    const items = reg[key].map((f) =>
      `<span class="at-reg-item">${esc(f.category || "?")} · ${esc(f.root_cause_group || "?")} ${fp(f)}</span>`
    ).join(" ");
    return `<div class="at-reg-row"><span class="at-reg-label">${badge(label, tone)}</span> ${items}</div>`;
  };
  const prior = reg.prior_audit_id
    ? `<div class="at-kv"><span class="k">prior audit</span><span class="v">${esc(reg.prior_audit_id)}</span></div>`
    : "";
  return `<details class="at-reg at-secondary">
    <summary class="at-secondary-summary"><span>回归对比</span><span class="at-secondary-hint">${["known", "new", "fixed", "not_detected", "unverified", "regressed"].reduce((total, key) => total + (reg[key] || []).length, 0)} 项</span></summary>
    <div class="at-secondary-body">
      ${prior}
      ${section("known", "known", "dim")}
      ${section("new", "new", "warn")}
      ${section("fixed", "已验收修复", "ok")}
      ${section("not_detected", "未再次检出", "dim")}
      ${section("unverified", "unverified", "warn")}
      ${section("regressed", "regressed", "bad")}
    </div>
  </details>`;
}

export function renderBundle(bundle, records, options = {}) {
  const sum = summarizeBundle(bundle);
  const byId = new Map((records || []).map((r) => [r.poc_id, r]));
  const dir = options.dir || "";
  const findingRows = (bundle.findings || []).map((f) => {
    const ref = (f.poc_refs || [])[0];
    const rec = ref ? byId.get(ref) : null;
    // 证据缺失必须如实显示为"证据缺失",不能兜底成"已验证"
    // (原则 1:UI 不显示强于链上证据的状态)。
    const replay = (rec || {}).replay || {};
    const runs = replay.runs;
    const runsText = typeof runs === "string" ? runs : JSON.stringify(runs || {});
    const outcome = rec ? (replay.outcome || "finding") : "__evidence_missing__";
    const tone = mapOutcome(outcome).tone;
    const markClass = tone === "ok" ? "at-mark-ok" : tone === "bad" ? "at-mark-bad" : "at-mark-dim";
    return `<article class="at-finding" data-poc="${esc(ref || "")}" data-sev="${esc(severityKey(f.severity))}">
      <details class="at-fevidence">
        <summary class="at-frow">
          <span class="at-mark ${markClass}"></span>
          <span class="at-ftitle">${esc(f.finding_id)} · ${esc(f.root_cause_group)}</span>
          <span class="at-cat">${esc(f.category)}</span>
          <span class="at-sev">${esc(severityLabel(f.severity))}</span>
          ${outcomeBadge(outcome)}
        </summary>
        <div class="at-fdetail">
          <div class="at-kv"><span class="k">目标</span><span class="v">${esc(sum.target)}</span></div>
          ${f.fingerprint ? `<div class="at-kv"><span class="k">稳定指纹</span><span class="v at-mono">fp:${esc(String(f.fingerprint).slice(0, 8))} · ${esc(
            String(f.fingerprint)
          )}${f.semantic_fingerprint ? ` · semantic ${esc(String(f.semantic_fingerprint))}` : ""}</span></div>` : ""}
          <div class="at-kv"><span class="k">目标哈希</span><span class="v">${esc(sum.manifest)}</span></div>
          <div class="at-kv"><span class="k">oracle</span><span class="v">${esc((rec || {}).oracle ? rec.oracle.spec || "—" : "—")}</span></div>
          <div class="at-kv"><span class="k">负对照</span><span class="v">${esc((rec || {}).negative_control ? rec.negative_control.result || "—" : "—")}</span></div>
          ${(rec || {}).notes ? `<div class="at-kv"><span class="k">证据摘要</span><span class="v">${esc(String(rec.notes).slice(0, 600))}</span></div>` : ""}
          <div class="at-caps">${capabilityChips(rec ? (rec.capability_manifest || {}).declared : undefined)}</div>
          <div class="at-kv"><span class="k">重放</span><span class="v">${
            esc(runsText)
          } · 阈值 ${esc(replay.threshold || "—")}</span></div>
        </div>
      </details>
      ${renderDisposition(f, dir)}
    </article>`;
  }).join("");

  const pendingRows = (records || [])
    .filter((r) => r.poc_id && (r.replay || {}).outcome !== "finding")
    .map((r) => {
      const outcome = (r.replay || {}).outcome;
      return `<div class="at-cand">
        <span class="at-mark at-mark-dim"></span>
        <span class="at-ftitle">${esc(r.poc_id)} · ${esc(r.rule_id)}</span>
        ${outcomeBadge(outcome)}
      </div>`;
    }).join("");

  const reaFacts = options.reaFacts || null;
  return `
  <header class="at-bhead">
    <div class="at-head-row">
      <h1 class="at-title">发现账本</h1>
      <span class="at-audit-id at-mono">${esc(sum.auditId)}</span>
    </div>
    <div class="at-target at-mono" title="${esc(sum.target)}">${esc(sum.target)}</div>
    <div class="at-overview" aria-label="审计概览">
      <span><strong>${esc(String(sum.findings))}</strong> 项发现</span>
      <span><strong>${esc(String(sum.evidence))}</strong> 条证据</span>
      <span><strong>${esc(String(sum.uncovered))}</strong> 个未覆盖面</span>
    </div>
  </header>
  <section class="at-findings" aria-label="审计发现">
    <div class="at-section-heading"><h2>发现</h2><span>展开查看证据与重放记录</span></div>
    <div class="at-ledger">
      ${findingRows || '<div class="at-none dim">本包内没有晋升的发现</div>'}
      ${pendingRows}
    </div>
  </section>
  <div class="at-secondary-stack">
    ${renderAuthorization(bundle)}
    ${renderReaEvidence(bundle, dir)}
    ${renderReaFacts(reaFacts)}
    ${renderUncovered(bundle)}
    ${renderCoverage(bundle)}
    ${renderExternalTools(bundle)}
    ${options.chain ? renderChain(options.chain) : ""}
    ${options.specGap ? renderSpecGap(options.specGap) : ""}
    ${options.regression ? renderRegression(options.regression) : ""}
  </div>
  <div class="at-note dim">状态仅来自 poc-evidence 的 outcome；处置与证据事件写入签名链。</div>`;
}

export function renderBundles(entries) {
  return (entries || []).map((e) => bundleItemHtml(e, false)).join("")
    || '<div class="at-none dim">还没有审计包——先运行 python -m flowaudit.cli audit &lt;target&gt;</div>';
}

export async function init({ fetchImpl = fetch, root = document, host = null,
                             onSelect = null } = {}) {
  // 统一壳传 host=#main 元素;host 未给时回退 root(document)。
  const scope = host || root;
  const main = scope.querySelector("#at-main");
  if (!main) return;
  // 账本宿主收进 rail-body（rail 在 #main 之外，renderMain 不销毁它）。
  // 统一壳测试桩直接供给 #at-bundles；独立用法（无 rail）无感降级。
  let side = scope.querySelector("#at-bundles");
  if (!side) {
    const railBody = document.getElementById("rail-body");
    if (!railBody) return;
    railBody.innerHTML = '<aside class="at-side" id="at-bundles"><div class="at-none dim">加载中…</div></aside>';
    side = document.getElementById("at-bundles");
  }
  // 并发守卫:快速连点两个 bundle 时,只有最新一次点击允许写 main。
  let requestSeq = 0;
  let payload;
  try {
    const res = await fetchImpl("/api/audit/bundles");
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    payload = await res.json();
  } catch {
    side.innerHTML = '<div class="at-none dim">无法连接控制台 API</div>';
    return;
  }
  side.innerHTML = renderBundles(payload.bundles);
  side.querySelectorAll(".at-bitem").forEach((el) => {
    el.addEventListener("click", async () => {
      const seq = ++requestSeq;
      side.querySelectorAll(".at-bitem").forEach((b) => b.classList.remove("at-sel"));
      el.classList.add("at-sel");
      const dir = el.getAttribute("data-dir");
      // 壳侧挂钩:统一壳用它写 #/audit/<dir>;独立用法不传即无感。
      if (onSelect) { try { onSelect(dir); } catch { /* hash 写失败不阻断渲染 */ } }
      let bundle;
      try {
        const res = await fetchImpl(`/api/audit/bundle/${encodeURIComponent(dir)}`);
        if (!res.ok) throw new Error(`HTTP ${res.status}`);
        bundle = await res.json();
      } catch (err) {
        if (seq === requestSeq) {
          main.innerHTML = `<div class="at-none">审计包加载失败( ${
            esc(String((err && err.message) || err))
          } )——包目录可能已被移除或服务不可用。</div>`;
        }
        return;
      }
      if (seq !== requestSeq) return;
      const refs = bundle.poc_evidence_refs || [];
      // 证据读取失败的条目被丢弃而不是伪装成证据;对应 finding 会显示
      // "证据缺失"徽章(原则 1:UI 不显示强于链上证据的状态)。
      const records = (await Promise.all(refs.map(async (ref) => {
        try {
          const r = await fetchImpl(
            `/api/audit/evidence/${encodeURIComponent(dir)}/${encodeURIComponent(ref)}`);
          if (!r.ok) return null;
          const doc = await r.json();
          return doc && typeof doc === "object" && doc.poc_id ? doc : null;
        } catch {
          return null;
        }
      }))).filter(Boolean);
      if (seq !== requestSeq) return;
      const current_dispositions = {};
      for (const fd of bundle.findings || []) {
        current_dispositions[fd.finding_id] = fd.operator_disposition || "";
      }
      let reaFacts = null;
      const factsPath = (bundle.rea_facts_ref || {}).path;
      if (typeof factsPath === "string" && factsPath) {
        const filename = factsPath.split("/").pop();
        try {
          const response = await fetchImpl(
            `/api/audit/rea/${encodeURIComponent(dir)}/${encodeURIComponent(filename)}`,
          );
          if (response.ok) reaFacts = await response.json();
        } catch {
          reaFacts = null;
        }
      }
      let chain = null;
      try {
        const chainRes = await fetchImpl(`/api/audit/chain/${encodeURIComponent(dir)}`);
        if (chainRes.ok) chain = await chainRes.json();
      } catch { chain = null; }
      let specGap = null;
      try {
        const sgRes = await fetchImpl(`/api/audit/spec-gap/${encodeURIComponent(dir)}`);
        if (sgRes.ok) specGap = await sgRes.json();
      } catch { specGap = null; }
      let regression = null;
      try {
        const regRes = await fetchImpl(`/api/audit/regression/${encodeURIComponent(dir)}`);
        if (regRes.ok) regression = await regRes.json();
      } catch { regression = null; }
      if (seq !== requestSeq) return;
      main.innerHTML = renderBundle(bundle, records, { dir, reaFacts, chain, specGap, regression });
      main.querySelectorAll(".at-disp-select").forEach((select) => {
        select.addEventListener("change", async () => {
          const findingId = select.getAttribute("data-finding");
          const disposition = select.value;
          // 处置是操作员决定,必须给出可见结果:成功"已记录",失败回滚并显示原因。
          let status = select.parentElement.querySelector(".at-disp-status");
          if (!status) {
            status = document.createElement("span");
            status.className = "at-disp-status";
            select.parentElement.appendChild(status);
          }
          status.textContent = "记录中…";
          try {
            const res = await fetchImpl(
              `/api/audit/disposition/${encodeURIComponent(dir)}/${encodeURIComponent(findingId)}`,
              { method: "POST", headers: { "Content-Type": "application/json" },
                body: JSON.stringify({ disposition }) },
            );
            if (!res.ok) {
              const err = await res.json().catch(() => ({}));
              throw new Error(err.error || `HTTP ${res.status}`);
            }
            current_dispositions[findingId] = disposition;
            status.textContent = "已记录";
            // 处置已落链:立即刷新链区段,操作员应该马上看到自己的事件进链,
            // 而不是等下次开包才发现。
            try {
              const chainRes = await fetchImpl(`/api/audit/chain/${encodeURIComponent(dir)}`);
              if (chainRes.ok) {
                const chainEl = main.querySelector(".at-chain");
                if (chainEl) {
                  const wasOpen = chainEl.tagName === "DETAILS" && chainEl.open;
                  chainEl.outerHTML = renderChain(await chainRes.json());
                  if (wasOpen) main.querySelector(".at-chain").open = true;
                }
              }
            } catch { /* 链刷新失败不影响处置结果 */ }
          } catch (err) {
            select.value = current_dispositions[findingId] || "";
            status.textContent = `记录失败:${String((err && err.message) || err)}`;
          }
        });
      });
    });
  });
}

/* 自动启动守卫已随独立 audit.html 退役:统一壳由 app.js 的 renderAudit()
   在 surface 渲染后显式调用 init({ host, onSelect });纯函数导入无副作用,
   node --test 直接覆盖。 */


/* ================================================================ 统一壳接线（工厂）
   自 app.js 迁入（拆分切片 2）：审计台 surface 的壳层接线——进入收尾、
   hash 维护、深链预选与死链自愈。app.js 只保留三个挂点：
   MODE_ENTRY 的 audit 项、hashchange 监听、DOMContentLoaded 深链分支。
   deps 注入 app 侧关注点（浮层收尾/导航/chrome/mode 读取），
   纯渲染函数不受影响。 */

export function createAuditSurface(deps) {
  const d = deps;
  let renderEpoch = 0;

  function writeAuditHash(dir) {
    const next = dir ? `#/audit/${dir}` : "#/audit";
    if (location.hash !== next) history.replaceState(null, "", next);
  }

  function healAuditDeepLink() {
    writeAuditHash("");
    document.querySelectorAll("#at-bundles .at-bitem.at-sel")
      .forEach(b => b.classList.remove("at-sel"));
    const detail = document.getElementById("at-main");
    if (detail) {
      detail.innerHTML = '<div class="at-none dim">从右侧「发现账本」选择一次审计，查看它的发现与证据。</div>';
    }
  }

  async function renderAudit() {
    const epoch = ++renderEpoch;
    d.beforeEnter();
    d.setChrome();
    // 发现账本收进右上 rail：进审计台自动展开（用户可随时 × 收起）。
    d.openRail?.();
    // deep link 必须在写 hash 之前捕获——writeAuditHash("") 会把 #/audit/<dir> 抹掉
    const preselect = auditHashTarget(location.hash) || "";
    d.renderMain(auditShellHtml(), { mode: "audit" });
    if (!preselect) writeAuditHash("");
    await init({
      host: document.getElementById("main"),
      onSelect: (dir) => writeAuditHash(dir),
      fetchImpl: d.fetchImpl || fetch,
    });
    // deep link(#/audit/<dir>):包列表就绪后点击对应条目;期间用户切走、
    // 再次导航或 hash 已变化则放弃,防止过期请求重新选中旧包。
    if (epoch !== renderEpoch || d.getMode() !== "audit" || !preselect
        || auditHashTarget(location.hash) !== preselect) return;
    const item = document.querySelector(
      `#at-bundles .at-bitem[data-dir="${CSS.escape(preselect)}"]`);
    if (item) item.click();
    else healAuditDeepLink();
  }

  return { renderAudit, healAuditDeepLink, writeAuditHash };
}
