/* Governance UI projections. No fabricated activity or model dispatch. */
import { esc, num } from "./format.js";

/* 治理台首页外壳：对齐 Kimi Work 首页骨架——标识 + 大标题 + 居中 composer。
   外壳渲染在对话流（aria-live）之外：composer 是单实例节点，住在 #gov-stage-dock，
   对话流重绘碰不到它；一旦有了对话，外壳整体清空、composer 回到吸底 dock。
   标题仍叫 #gov-home-title：进入对话后它必须从 DOM 消失（e2e 契约）。 */
export function governanceHomeShellHtml(avatar = "") {
  return '<div class="gov-home-brand">' +
    '<div class="stage-mascot">' + avatar + '</div>' +
    '<div class="moonshot-kicker"><span class="moonshot-pixel" aria-hidden="true"></span><span>FCODE</span><span class="stage-badge">GOVERNANCE</span></div>' +
    '<h1 class="stage-mark moonshot-title" id="gov-home-title">' +
    '<span class="moonshot-title-line">今天要</span><span class="moonshot-title-line">治理什么？<i class="moonshot-cursor" aria-hidden="true"></i></span></h1>' +
    '<p class="stage-note">选择目标，开始调查。让证据决定下一步。</p>' +
    '</div>' +
    '<div class="stage-dock" id="gov-stage-dock"></div>';
}

/* composer 之下的首页内容：三个命令胶囊（Kimi 的分类胶囊位）+ 二级折叠。
   命令说明原文保留在「命令」选择器里（core/gov-composer.js），首页只留动作与命令。 */
export function governanceHomeHtml({ crew = "", recent = "" } = {}) {
  return '<section class="gov-home gov-code-home" aria-labelledby="gov-home-title">' +
    '<div class="gov-start gov-action-grid" aria-label="治理命令">' +
    '<button class="gov-cmd stage-suggestion" type="button" data-gov-fill="/挖洞 "><span class="gov-action-icon" data-doodle="search" aria-hidden="true"></span><span class="gov-chip-label">发现问题</span><kbd class="gov-chip-cmd">/挖洞</kbd></button>' +
    '<button class="gov-cmd stage-suggestion" type="button" data-gov-fill="/判断"><span class="gov-action-icon" data-doodle="clipboard-list" aria-hidden="true"></span><span class="gov-chip-label">审查发现</span><kbd class="gov-chip-cmd">/判断</kbd></button>' +
    '<button class="gov-cmd stage-suggestion" type="button" data-gov-fill="/链 "><span class="gov-action-icon" data-doodle="shield-check" aria-hidden="true"></span><span class="gov-chip-label">验证证据</span><kbd class="gov-chip-cmd">/链</kbd></button>' +
    '</div>' +
    '<div class="gov-home-secondary">' +
    '<details data-case-list data-activity-key="case-list"><summary><b>Work 交付复核</b><span>继续调查与核验</span></summary><div data-case-rows></div></details>' +
    '<details class="gov-recent-details"><summary><b>最近运行</b><span>回到上次的工作</span></summary>' + recent + '</details>' +
    '<details class="gov-lifecycle"><summary><span data-doodle="info" aria-hidden="true"></span><b>治理能力与执行边界</b><span>发现 · 复现 · 修复 · 验收</span></summary>' +
    '<ol><li><b>发现</b><small>候选假设</small></li><li><b>复现</b><small>独立证据</small></li><li><b>修复</b><small>隔离候选</small></li><li><b>验收</b><small>独立裁决</small></li></ol>' +
    '<p>仓库级 Hunter 与语义复现目前为研究候选，尚未接入此治理台。现有审计、修复与验收入口保持可用，实际可执行范围由宿主授权决定。</p></details>' +
    '<details class="gov-crew-details"><summary><b>治理团队</b><span>角色编制 · 非实时在线状态</span></summary>' +
    '<div class="gov-code-crew">' + crew + '</div></details>' +
    '</div></section>';
}

/* Only kernel-verified events qualify. No absent/weak/broken chain is zero. */
export function shadowCandidatesHtml(chain) {
  const unavailable = !chain || chain.chain_intact !== true || chain.verification !== "kernel" ||
    !Array.isArray(chain.events) || !chain.events.length;
  if (unavailable) return '<section class="gov-shadow-panel"><div class="gov-section-label"><h2>待验证假设</h2></div><p class="gov-shadow-note">缺少完整的内核校验事件链，无法确认候选记录。</p></section>';
  const rows = new Map();
  for (const event of chain.events) {
    const d = event?.payload?.detail || {};
    const id = d.candidate_id;
    if (typeof id !== "string" || !id) continue;
    if (event.type === "candidate_proposed" && (d.actor === "model-shadow" || d.candidate_kind === "model-hypothesis")) {
      rows.set(id, { ...d, status: "待验证" });
    } else if (rows.has(id)) {
      if (event.type === "finding_promoted") rows.get(id).status = "已晋升 · 见独立记录";
      if (event.type === "candidate_pruned") rows.get(id).status = "已剪枝";
      if (event.type === "candidate_dismissed") rows.get(id).status = "已驳回";
      if (event.type === "semantic_reproduction_result") {
        rows.get(id).status = ({ REPRODUCED: "已复现 · 待核对晋升", NOT_REPRODUCED: "未复现", UNKNOWN: "证据不足" })[d.status] || "待核对";
      }
    }
  }
  const values = [...rows.values()];
  const body = values.length ? values.map(row => {
    const refs = Array.isArray(row.evidence_refs) ? row.evidence_refs : [];
    return '<details class="gov-shadow-row"><summary><code>' + esc(row.candidate_id) + '</code><b>' +
      esc(row.hypothesis || "未记录假设") + '</b><span>' + esc(row.status) +
      '</span></summary><div class="gov-shadow-detail"><p>验证方案：' + esc(row.verification_plan || "未提供") +
      '</p><p>引用：' + esc(refs.join(" · ") || "未提供") +
      '</p><p>模型严重度推测：' + esc(row.severity_guess || "未评级") + '（非正式裁决）</p></div></details>';
  }).join("") : '<p class="gov-shadow-note">本次已验证事件链未登记模型假设；不代表目标不存在问题。</p>';
  return '<section class="gov-shadow-panel" aria-label="模型候选假设"><div class="gov-section-label"><h2>模型候选假设</h2><span>' +
    num(values.length) + ' 条历史记录 · 不计入确认缺陷</span></div>' + body + '</section>';
}
