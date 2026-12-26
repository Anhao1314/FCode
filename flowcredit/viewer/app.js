import { caseHtml, loadCases, readGovJson } from "./core/gov-cases.js";
import { integrityState } from "./core/gov-integrity.js";
import { runActivityHtml, evidenceActivityHtml } from "./core/gov-activity.js";
import { commandMatches, commandDraft, commandMenuHtml, govComposerCheck } from "./core/gov-composer.js";
import { applyChatEvent } from "./core/chat-streams.js";
import { govChatEntryHtml } from "./core/gov-chat-view.js";
import { captureDisclosures } from "./core/chat-reconcile.js";
import { patchChatLiveMessage } from "./core/chat-live.js";
import { governanceHomeHtml, governanceHomeShellHtml, shadowCandidatesHtml } from "./core/gov-overview.js";
"use strict";

import {
  verifyChain, esc, pct, pp, num, shortHash, stripTags,
} from "./core/format.js";
import { chatVisibleText, parseSseFrame } from "./core/chat-format.js";
import { renderAssistantMarkdown as renderMarkdown } from "./core/dynamic-components.js";
import { createLatestGate, createRunsPoller, settleLatest } from "./core/latest.js";
import { resolveModelLabel, traceModelLabel } from "./core/model-label.js";
import { composerKeyAction, commitCancelAction } from "./core/keyboard.js";
import { composerMode } from "./core/composer-mode.js?v=2";
import { routeIntent } from "./core/intent-router.js?v=2";
import { ledgerCardHtml, statusCardHtml, scheduledCardHtml } from "./core/workspace-cards.js";
import { filterSlashCommands } from "./core/slash-scope.js";
import { chainCardHtml, judgmentsCardHtml } from "./core/gov-cards.js";
import { parseGovAuditArgs } from "./core/gov-args.js";
import { govSwarmFormHtml, govSwarmListHtml } from "./core/gov-swarm.js";
import {
  aggregateTargets, filterFindings, govSummaryHtml,
  findingsToolbarHtml, findingsTableHtml, findingDetailHtml, govTargetsHtml,
} from "./core/gov-workbench.js";
import { evolutionBodyHtml } from "./core/evolution-view.js";
import {
  govBotSummaryHtml, govBotRosterHtml, govBotDispatchHtml, govBotChannelHtml,
  govBotRoutineFormHtml, govBotRoutinesHtml, govBotDetailHtml, govHomeCrewHtml,
} from "./core/gov-bots.js";
import { govPlanListHtml } from "./core/gov-plans.js";
import { applyChromeState } from "./core/chrome.js";
import { createReviewUI } from "./app/review.js";
import { createChatRuns } from "./app/chat-runs.js";
import { createRunEvidence } from "./app/run-evidence.js";
import { createProjectWork, isProjectTrace } from "./app/project-work.js";
import { goalSatisfied, goalStatusHtml } from "./core/goal-status.js";
import { createChatConfig } from "./app/chat-config.js";
import { createChatUI } from "./app/chat-ui.js";
import { createArtifactWorkspace } from "./app/artifact-workspace.js";
import { createPreviewPane } from "./app/preview-pane.js";
import { createSidebar } from "./app/sidebar.js?v=2";
import { createPages } from "./app/pages.js";
import { createMarketplace } from "./app/marketplace.js";
import {
  fmtCountdown,
} from "./app/approval-card.js";
import { createThreadSurface } from "./app/thread-surface.js";
import { createRunActions } from "./app/run-actions.js";
import {
  queuePanelHtml, queueMove, queueMoveTo, queueDropIndex,
} from "./app/queue-panel.js";
import { createLiveSessions, writeStopFlag } from "./app/live-sessions.js";
import { createIntake } from "./app/intake.js?v=172";
import { createSettings } from "./app/settings.js";
import { createComposerPanel } from "./app/composer-panel.js?v=5";
import { createCommandPalette } from "./app/command-palette.js?v=4";
import { mountZkShell } from "./app/zk-shell.js";
import { mountZkComposer } from "./app/composer-zk.js";
import { doodleSvg, hydrateDoodles } from "./core/doodles.js";
import {
  lastBudget,
} from "./app/task-thread.js";
import { chatMessageHtml } from "./core/chat-view.js";
import { aiAvatarHtml } from "./core/ai-avatar.js";
import { actionCardHtml, mirrorFrom, runMirrorHtml } from "./core/run-card.js";
import { moonshotStageHtml } from "./core/moonshot-stage.js";
import { composerAddMenuHtml, workAddMenuHtml } from "./core/composer-add-menu.js";
import { mentionQueryAt, insertWorkspaceMention, workspaceMentionHtml } from "./core/workspace-mention.js";
import { bindLatestScroll, bindWorkspaceNavigation, auditHashTarget } from "./core/work-surface.js?v=2";
import {
  chatRowsHtml, chatSectionHtml,
} from "./core/side-nav.js?v=2";
/* 审计台的纯证据渲染仍复用 audit-view；合并后的页面状态由 app.js 的
   govWork 单一状态机持有，不再启动第二套 audit surface。 */
import {
  findingEvidenceHtml, renderAuthorization, renderChain, renderCoverage,
  renderExternalTools, renderReaEvidence, renderUncovered,
} from "./audit/audit-view.js";

/* =================================================================== 边界声明
   本轮结构重构只允许改“生成 DOM 的渲染函数”。
   - 不可改：core/format.js 的链验证；store/sessions 状态机；SSE apply/attach；
     预算比较与提交；审批/插话/报告/设置等 API 调用；data-* 事件契约。
   - 可改：下面标成 RENDER LAYER 的模板函数，以及混合函数里的模板字符串。
   - 混合函数（render/liveApply/syncLiveRounds 等）只允许更换模板与插槽
     包装，不允许改比较时机、缓存字段或调用顺序。
   ------------------------------------------------------------------- data */

const SCENARIOS = [
  ["full",          "完整研究"],
  ["tool-denied",   "越权工具"],
  ["budget",        "预算耗尽"],
  ["budget-resume", "预算追加"],
  ["crash",         "崩溃恢复"],
  ["unknown",       "未知对账"],
  ["open-ended",    "开放问题"],
];
/* SCENARIOS 现在只作 label 字典：把运行记录的 template key 翻译成中文标题。
   内置示例场景入口已随打包 mock traces 一并移除；数据可由 demo.py 生成到
   work/demo/ 后经 ?trace= 加载，或由 server.py 的真实运行产生。 */

const EVENT_DOT = {
  task_created: "", model_started: "info", model_unknown: "warn", model_reconciled: "ok",
  plan_validated: "", plan_updated: "", execution_started: "", tool_started: "info",
  tool_denied: "bad", tool_succeeded: "ok", verification_started: "info",
  task_succeeded: "ok", task_failed: "bad", task_stopped: "warn",
  approval_requested: "warn", approval_granted: "ok", approval_denied: "bad", approval_aborted: "warn",
  plan_steered: "info", budget_adjusted: "info", control_rejected: "bad", task_resumed: "info",
  operator_message: "you", memory_recalled: "info",
  policy_requested: "info", policy_decided: "info", auto_action: "ok",
  review_decided: "you",
};

/* 人的决定：审批、计划修订、预算调整、续跑、运行中消息、判断记录 */
const HUMAN_EVENTS = new Set([
  "approval_requested", "approval_granted", "approval_denied", "approval_aborted",
  "plan_steered", "budget_adjusted", "control_rejected", "task_resumed", "operator_message",
  "review_decided",
]);

const APPROVAL_MODES = [
  ["consequential", "关键审批", "只在会改变结论或宣告受阻的动作前暂停"],
  ["all", "逐步审批", "每次工具调用都等你确认"],
  ["off", "自动", "不暂停；权限门控与预算仍然生效"],
];


const ICON = {
  folder:  '<svg class="i" viewBox="0 0 24 24"><path d="M3 7a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z"/></svg>',
  branch:  '<svg class="i" viewBox="0 0 24 24"><circle cx="6" cy="6" r="2.4"/><circle cx="6" cy="18" r="2.4"/><circle cx="18" cy="9" r="2.4"/><path d="M6 8.4v7.2M6 12h6a4 4 0 0 0 4-4v-.6"/></svg>',
  key:     '<svg class="i" viewBox="0 0 24 24"><circle cx="8" cy="14" r="3.4"/><path d="m10.5 11.5 8-8M15 7l2.5 2.5M12.5 9.5 15 12"/></svg>',
  file:    '<svg class="i" viewBox="0 0 24 24"><path d="M6 3h8l4 4v14H6z"/><path d="M14 3v4h4"/></svg>',
  term:    '<svg class="i" viewBox="0 0 24 24"><rect x="3" y="4" width="18" height="16" rx="2"/><path d="m7 9 3 3-3 3M13 15h4"/></svg>',
  alert:   '<svg class="i" viewBox="0 0 24 24"><path d="M12 4 2.8 19.5h18.4z"/><path d="M12 10v4M12 17h.01"/></svg>',
  check:   '<svg class="i" viewBox="0 0 24 24"><path d="m5 12.5 4.5 4.5L19 7.5"/></svg>',
  x:       '<svg class="i" viewBox="0 0 24 24"><path d="M6 6l12 12M18 6 6 18"/></svg>',
  circle:  '<svg class="i" viewBox="0 0 24 24"><circle cx="12" cy="12" r="7.5"/></svg>',
  lock:    '<svg class="i" viewBox="0 0 24 24"><rect x="5" y="11" width="14" height="9" rx="2"/><path d="M8 11V8a4 4 0 0 1 8 0v3"/></svg>',
  thought: '<svg class="i" viewBox="0 0 24 24"><circle cx="5" cy="12" r="1.4"/><circle cx="12" cy="12" r="1.4"/><circle cx="19" cy="12" r="1.4"/></svg>',
  inkTick: '<svg class="i ink-tick" viewBox="0 0 24 24"><path d="M4.5 12.8c2.2 1.4 4 3.1 5.6 5.1 2.9-4.4 6-7.6 9.4-9.8" /></svg>',
};

/* 失败原因的用户语言；代码仍保留在结果卡下方，方便审计 */
const FAILURE_REASONS = {
  BUDGET_EXCEEDED: "预算已耗尽",
  ROUND_LIMIT: "达到轮次上限",
  OPERATOR_DENIED: "操作员拒绝了关键工具调用",
  PLAN_BLOCKED: "计划被阻塞",
  PLAN_EXHAUSTED: "计划已没有可执行步骤",
  NO_PROGRESS: "连续多轮没有写入，Runtime 已停止空转",
  REPAIR_BUDGET_EXCEEDED: "修复预算耗尽，Runtime 已停止无效重试",
  INSUFFICIENT_EVIDENCE: "证据不足，无法给出结论",
  EVIDENCE_INVALID: "模型给出的证据引用格式不合法",
  GOAL_DELIVERABLE_MISSING: "缺少必需交付物，用户目标尚未完成",
  STOPPED_BY_OPERATOR: "操作员停止了运行",
};

/* 判断记录：决定写进签名链，标签同时用于结果面与事件摘要。 */
const REVIEW_DECISIONS = [
  { key: "accept", label: "接受判断", requiresReason: false, hint: "理由可选", placeholder: "可补充接受依据（可选）" },
  { key: "needs_evidence", label: "需要补材料", requiresReason: true, hint: "写明缺什么", placeholder: "缺哪份材料、哪个口径，下一步由谁补" },
  { key: "qualified", label: "保留意见", requiresReason: true, hint: "写明保留措辞", placeholder: "保留意见的措辞与适用范围" },
  { key: "redo", label: "退回重做", requiresReason: true, hint: "写明退回原因", placeholder: "退回原因与需要重做的范围" },
];
const REVIEW_LABEL = Object.fromEntries(REVIEW_DECISIONS.map(item => [item.key, item.label]));
const REVIEW_DECISION = Object.fromEntries(REVIEW_DECISIONS.map(item => [item.key, item]));
/* 历史判断的计数行用短标签，避免在窄屏上折成两行 */
const REVIEW_COUNT_LABEL = {
  accept: "接受",
  needs_evidence: "补材料",
  qualified: "保留意见",
  redo: "退回",
};
const dot = cls => `<span class="ev-dot ${cls || ""}"></span>`;

/* 桌面壳桥：浏览器里返回 null，桌面端返回 pywebview 原生 API */
function desktopBridge() {
  return (window.pywebview && window.pywebview.api) ? window.pywebview.api : null;
}
window.addEventListener("pywebviewready", () => {
  window.__fcodeDesktop = true;
  document.body.classList.add("desktop");
});

/* ------------------------------------- MIXED — 统计计算（不改）+ 状态行渲染 */
/* Codex TUI 的底栏：当前模型、轮次、预算用量与快捷键，常驻不占正文。 */
function setStatusline(leftHtml, rightText) {
  const el = document.getElementById("statusline");
  if (!el) return;
  el.innerHTML = `<span class="sl-left">${leftHtml}</span><span class="sl-right">${esc(rightText || "")}</span>`;
}

function updateStatusline() {
  paintModelBadge();
  if (ledgerOpen) {
    const finished = runHistory.filter(r => r.status !== "running");
    const succeeded = finished.filter(r => r.status === "succeeded").length;
    const totalCost = finished.reduce((sum, r) => sum + ((r.cost && r.cost.costMicrousd) || 0), 0);
    const rate = finished.length ? Math.round((succeeded / finished.length) * 100) : 0;
    setStatusline(`<b>工作台</b><span class="sl-sep">·</span>委托 ${runHistory.length} 项`,
      `成功率 ${rate}% · 总成本 ${num(totalCost)} µUSD · ⌘N 新建`);
    return;
  }
  const trace = shownTrace();
  if (!trace) {
    setStatusline("<b>FCode</b>", "⌘K 命令 · ⌘N 新建对话 · ⌘. 停止 · ↑↓ 历史");
    return;
  }
  const budget = lastBudget(trace);
  const lim = (budget && budget.limits) || {};
  const rounds = (trace.rounds || []).length;
  const statusMap = { succeeded: "成功", failed: "失败", denied: "拒绝", stopped: "已停止" };
  const s = activeSession();
  const terminal = (trace.terminal || {});
  const timedOut = terminal.status === "denied"
    && String((terminal.failure || {}).code || "").toUpperCase() === "APPROVAL_TIMEOUT";
  const state = s ? (s.finished ? "已结束" : `第 ${rounds} 轮`)
    : (timedOut ? "审批超时" : statusMap[terminal.status || ""] || terminal.status || "");
  const left = `<b>${esc(traceModelLabel(trace) || "模型未知")}</b> <span class="sl-sep">·</span> ${state ? esc(state) : "—"}`;
  const right = budget
    ? `调用 ${budget.calls_used}/${lim.max_calls ?? "?"} · 读取 ${budget.reads_used}/${lim.max_reads ?? "?"} · ${num(budget.cost_used_microusd)} µUSD · 令牌 ${num(budget.tokens_used)}`
    : "⌘K 命令 · ⌘N 新建对话";
  setStatusline(left, right);
}

const cache = new Map();
/* LOGIC LAYER — 单一 UI 状态源：视图键、激活会话、静态 trace、链校验与主区模式；sessions 仍只是会话注册表。 */
const store = {
  key: null,        // 当前视图键
  sessionId: null,  // 当前激活会话 id
  trace: null,      // 非会话视图的 trace
  check: null,      // 当前链校验结果
  mode: "run",      // 最近一次主区模式
};

/* 页面选择的世代号：旧请求即使后返回，也不得写当前 DOM。 */
const viewGate = createLatestGate();

function activeSession() {
  return store.sessionId ? sessions.get(store.sessionId) || null : null;
}

function shownTrace() {
  const s = activeSession();
  return (s && s.trace) || store.trace;
}
let railTab = "summary";
/* 证据面板是浮层，默认收起；打开动作只改变 CSS 状态，不影响任何运行数据。 */
let railOpen = false;
let railFilter = localStorage.getItem("fa.railFilter") || "key";
if (!["all", "human", "key"].includes(railFilter)) railFilter = "key";
const evExpanded = new Set();
let approvalMode = localStorage.getItem("fa.approval") || "consequential";
if (!APPROVAL_MODES.some(([key]) => key === approvalMode)) approvalMode = "consequential";
const MOTION_KEY = "fa.motion";
let motionOn = localStorage.getItem(MOTION_KEY) !== "0";

/* live console state */
const TPL_FALLBACK = { full: "完整研究", "tool-denied": "越权工具", budget: "预算耗尽", "budget-resume": "预算追加", crash: "崩溃恢复", unknown: "未知对账", "open-ended": "开放问题" };
let health = null;      // /api/health payload
let templates = [];     // /api/templates
let tplKey = "full";    // selected template
let chatThreads = [];   // /api/chat/threads（侧栏「对话」）
let chatModels = [];    // /api/chat/models（对话模式模型菜单）
let chatConfig = null;  // /api/settings/chat-config（脱敏后的配置）
let chatConfigSource = null; // 这份配置从哪来、是否比进程里的新（见 config_source）
const CHAT_MODEL_KEY = "fa.chatModel";
function loadChatModelChoice() {
  try {
    const parsed = JSON.parse(localStorage.getItem(CHAT_MODEL_KEY) || "{}");
    return {
      key: typeof parsed.key === "string" ? parsed.key : "mock",
      effort: parsed.effort === "high" ? "high" : "medium",
      touched: parsed.touched === true,
    };
  } catch {
    return { key: "mock", effort: "medium", touched: false };
  }
}
const chatModelChoice = loadChatModelChoice();
let chatModelTouched = chatModelChoice.touched === true;
function saveChatModelChoice(touched = chatModelTouched) {
  chatModelTouched = touched;
  try {
    localStorage.setItem(CHAT_MODEL_KEY, JSON.stringify({
      key: chatModelChoice.key,
      effort: chatModelChoice.effort,
      touched: chatModelTouched,
    }));
  } catch { /* quota */ }
}
const chat = {
  active: false,        // composer 当前属于一段对话，而不是委托/运行
  current: null,        // 打开的线程（含 messages）
  threads: [],
  streaming: false,
  abort: null,
  attachments: [],
  editing: null,
  paintTimer: null,
  limit: 50,
  total: 0,
  deleteArmed: null,
  deleteTimer: null,
  cards: new Map(),     // messageId -> proposal card state (draft/mode/sources/busy/error)
  mirrors: new Map(),   // messageId -> { runId, trace, live, es } — the run's own facts
};
let zkComposer = null; // ZCode 式 Composer 控制器（mountZkComposer）
let runHistory = [];    // /api/runs
let toolContracts = null; // /api/tools，工具契约（含版本与 effect）
let modules = [];         // /api/modules，域模块（金融研究 / 审计 / 量化…）

/* 模型与思考强度选择（对齐 kimi.com composer 的模型徽章形态）。
   选择只作用于“下一个新委托”；运行中的徽章只读展示该 run 实际模型。 */
const EFFORT_LEVELS = ["low", "medium", "high"];
const EFFORT_LABEL = { low: "低", medium: "中", high: "高" };
let modelCatalog = [];  // /api/models
let sharedModelDefault = "";  // /api/models 的 default 字段（env 优先级已在服务端施加）
let modelChoice = (() => {
  try { return JSON.parse(localStorage.getItem("fa.model") || "") || {}; } catch { return {}; }
})();
modelChoice = {
  key: typeof modelChoice.key === "string" ? modelChoice.key : "mock",
  effort: EFFORT_LEVELS.includes(modelChoice.effort) ? modelChoice.effort : "medium",
  touched: modelChoice.touched === true,
};
/* 草稿预览的预算联动：/api/models?template= 返回各模型在该模板下真实生效的
   预算顶（服务端是缩放的单一事实源），按模板缓存，选择器变更即失效。 */
let modelBudget = { template: "", models: null };
/* Fast 模式（Work 委托默认开启）：一轮多动作 + 原生工具调用 + 免逐步审批；
   项目走 git worktree，terminal 只能写工作区。关闭即回退严格路径
   （JSON 单动作 + 逐动作审批）。对话/治理/财务不受影响。 */
let fastMode = (() => {
  try { return localStorage.getItem("fa.fastMode") !== "0"; } catch { return true; }
})();
let computerUseMode = false; // 会话级：刷新即回默认关，避免"上次开了这次默认开"
let visionMode = false; // 会话级：截图发送到视觉模型属于出口，默认关

function setFastMode(on) {
  fastMode = on;
  try { localStorage.setItem("fa.fastMode", on ? "1" : "0"); } catch { /* 私有模式忽略 */ }
}
/* “+”附加面板：资料选择 / 工具注册表 / 预算微调。
   三项都是真实委托输入：scope 与 budget 随 spec 提交并被 run 线程消费。 */
const attach = {
  open: false,
  fromMenu: false,       // 从「添加内容」进入：详情层显示返回入口
  openGroup: null,       // 手风琴单开：null | tpl | sources | tools | budget
  corpus: [],
  tools: [],
  loadedTemplate: "",
  scope: new Set(),
  budget: null,          // null = 未改，用当前模型/模板的服务端草案
  sources: [],           // 通用委托：fetch_url 可访问的 URL 清单（spec.sources）
  sourcesDraft: "",
  project: loadProjectContext(),
  projectEditing: false,
  mcp: { servers: [], loaded: false },  // MCP 导入的真实可用性
};
const projectWork = createProjectWork({ esc });
let projects = [];

function loadProjectContext() {
  try {
    const saved = JSON.parse(localStorage.getItem("fa.workProject") || "{}");
    return {
      path: typeof saved.path === "string" ? saved.path : "",
      verification: typeof saved.verification === "string" && saved.verification ? saved.verification : "",
      projectId: typeof saved.projectId === "string" ? saved.projectId : "",
      name: typeof saved.name === "string" ? saved.name : "",
    };
  } catch {
    return { path: "", verification: "", projectId: "", name: "" };
  }
}

function saveProjectContext() {
  try { localStorage.setItem("fa.workProject", JSON.stringify(attach.project)); } catch { /* quota */ }
}

function renderProjectComposer() {
  const host = document.getElementById("project-composer");
  if (!host) return;
  const main = document.getElementById("main");
  const view = main?.dataset.view || "";
  const workHome = !!document.querySelector('#main[data-view="empty"] .moonshot-stage:not(.is-chat)');
  const workFollowUp = view === "run" && document.body.dataset.zone !== "gov";
  host.hidden = !(workHome || workFollowUp);
  host.innerHTML = projectWork.projectComposerHtml(attach.project, attach.projectEditing);
}

/* 项目 → composer 上下文。Work 的主区始终是对话/运行线程；
   项目列表与运行都住在侧栏，不复制第二套运行表单。 */
function bindProjectContext(project) {
  if (!project || !project.path) return;
  attach.project = {
    path: project.path,
    verification: project.verification || "",
    projectId: project.id,
    name: project.name || "",
  };
  saveProjectContext();
  renderProjectComposer();
  const input = document.getElementById("composer-ta");
  if (input) input.placeholder = `在「${project.name || "项目"}」中要完成什么？`;
}

function clearProjectContext() {
  attach.project = { path: "", verification: "", projectId: "", name: "" };
  try { localStorage.removeItem("fa.workProject"); } catch { /* storage denied */ }
  renderProjectComposer();
  const input = document.getElementById("composer-ta");
  if (input) input.placeholder = "描述你想完成的任务…";
}

function newWorkThread() {
  // Work 的新线程从统一输入舞台开始：sendTask 分流纯对话与任务。
  // 任务仍走 intake → /api/runs；审批/模型/Fast 仍由 Work chrome 显示。
  viewGate.begin();
  previewRetainRun(null);
  if (intake.active) closeIntake(false);
  if (settingsOpen) closeSettingsPage(false);
  if (activeSession()) detachLive();
  store.key = null;
  store.trace = null;
  chat.active = false;
  chat.current = null;
  chat.streaming = false;
  renderNav();
  renderMain(stageEmptyHtml("选择一个项目，或直接描述任务。关键操作仍由你确认。", { work: true }), { mode: "empty" });
  paintChatChrome(false);
  setWorkChrome();
  document.getElementById("tb-title").textContent = "新任务";
  // Work 舞台强制通用模板：tplKey 可能残留 finance（看过一次完整研究/finance
  // 运行就会变），不重置会让 Work 提交走 finance 问卷与 finance 运行。
  if (templates.some(t => t.key === "general-research")) setTemplate("general-research");
  setComposerRunning(false);
  paintModelBadge();
  const input = document.getElementById("composer-ta");
  if (input) {
    input.value = "";
    autosize(input);
    input.placeholder = attach.project.projectId
      ? `在「${attach.project.name || "项目"}」中要完成什么？`
      : "描述你想完成的任务…";
    input.focus();
  }
  renderChatAttachChips();
  paintSendState();
}

function startWorkRun(project) {
  if (!project) return;
  bindProjectContext(project);
  newWorkThread();
  toast(`项目已选中：${project.name || project.path}`);
}

/* 多会话：每个 run 一个会话对象；后台会话保持 SSE 流，只是不渲染 */
const sessions = new Map();

/* ---------------------------------------------------------------- helpers */

/* RENDER LAYER — 主区唯一 DOM 入口；innerHTML/dataset/scroll 可调，状态赋值只保留 mode。 */
function renderMain(html, { mode = "run", scroll = null } = {}) {
  const main = document.getElementById("main");
  if (!main) return;
  hideConnectionStatus();
  // 救援：舞台态时 composer 住在 #main 的 stage-dock 里，必须先搬回 footer，
  // 否则下面的 innerHTML 替换会连同单实例节点与其事件绑定一起销毁
  // （治理首页的 #gov-stage-dock 同一个约定，所以选择器按 class 匹配两处）
  const liveComposer = document.querySelector(".stage-dock > .composer");
  if (liveComposer) {
    const wrap = document.querySelector(".composer-wrap");
    if (wrap) wrap.appendChild(liveComposer);
    const appEl = document.getElementById("app");
    appEl?.classList.remove("stage-mode");
    appEl?.classList.remove("gov-stage-mode");
  }
  main.innerHTML = html;
  delete main.dataset.liveRunId;
  // 离开审计面就清掉 #/audit hash:URL 必须始终反映当前 surface,否则用户
  // 刷新/分享时会被旧深链拽回审计台。renderMain 是视图变更的唯一入口,
  // 「新对话」等不经过 renderMode 的路径也在这里被覆盖。
  const previousView = main.dataset.view;
  if (previousView === "audit" && mode !== "audit"
      && auditHashTarget(location.hash) !== null) {
    history.replaceState(null, "", location.pathname + location.search);
  }
  main.dataset.view = mode;
  store.mode = mode;
  // rail 三模式跟随视图：治理团队面=频道，审计台=发现账本，其余=任务详情。
  setRailMode(mode === "gov" && govSurface === "team" ? "channel"
    : mode === "audit" ? "ledger" : "trace");
  paintNavActive();
  setStageMode(mode === "empty");
  document.getElementById("app")?.classList.toggle("chat-mode", mode === "chat");
  renderProjectComposer();
  // composer 只属于对话语境：功能页（账本 / 判断记录 / 审计台 / 定时任务 / 设置）
  // 不显示输入框。治理台对话面由 renderGovDialog 自己放回输入框；审计台
  // 是独立 view，命令统一回治理对话面输入。
  const composerWrap = document.querySelector(".composer-wrap");
  if (composerWrap) composerWrap.hidden = (mode === "gov" || mode === "audit"
    || mode === "reviews" || mode === "scheduled" || mode === "ledger"
    || mode === "settings" || mode === "market");
  const scroller = document.querySelector(".main");
  if (scroll === "top" && scroller) scroller.scrollTop = 0;
  else if (scroll === "bottom" && scroller) scroller.scrollTop = scroller.scrollHeight;
}

/* 治理视图的 composer 瘦身：隐藏审批 / 附件按钮，输入框默认走自然语言意图，
   模型自动判断角色与动作；旧斜杠命令只保留隐藏兼容路径，不再作为主界面。 */
const GOV_PLACEHOLDER = "直接描述你想治理什么，例如：帮我审计 https://example.org/demo";

const govInput = { items: [], index: 0, history: [], historyIndex: -1, before: "" };
let govDialogEpoch = 0;
function govComposerActive() {
  return document.getElementById("main")?.dataset.view === "gov" && govSurface === "dialog";
}
function closeGovPicker() {
  const menu = document.getElementById("gov-command-menu");
  if(menu) menu.hidden=true;
  document.getElementById("gov-command-toggle")?.setAttribute("aria-expanded","false");
  document.getElementById("composer-ta")?.removeAttribute("aria-activedescendant");
  document.getElementById("composer-ta")?.removeAttribute("aria-controls");
  govInput.items=[];govInput.index=0;
}
function paintGovInput() {
  if(!govComposerActive())return;
  const ta=document.getElementById("composer-ta");
  const btn=document.getElementById("send");
  if(govChat.streaming){
    document.getElementById("gov-composer-hint").textContent="";
    btn.disabled=false;
    btn.classList.add("stop");
    btn.title="停止生成";
    btn.setAttribute("aria-label","停止生成");
    btn.innerHTML='<span class="stop-glyph"></span>';
    return;
  }
  const check=govComposerCheck(ta.value);
  /* 提示只在「需要操作员补东西」时出现：空输入由占位符说明，可发送态由发送按钮
     与右侧「提案需确认」胶囊说明。同一句话在工具条里再说一遍只会被截断。 */
  const hint = !health?.live
    ? "治理服务未连接"
    : (check.mode === "empty" || check.ok ? "" : check.hint);
  document.getElementById("gov-composer-hint").textContent=hint;
  btn.classList.remove("stop");
  btn.title="发送消息";
  btn.setAttribute("aria-label","发送消息");
  btn.innerHTML='<span data-doodle="arrow-up"></span>';
  hydrateDoodles(btn);
  btn.disabled=!check.ok || !(health && health.live);
}
function showGovPicker(force=false, keepIndex=false) {
  if(!govComposerActive())return;
  const ta=document.getElementById("composer-ta");
  const menu=document.getElementById("gov-command-menu");
  const items=commandMatches(ta.value,force);
  if(!items.length){closeGovPicker();return;}
  govInput.items=items;
  govInput.index=keepIndex?Math.max(0,Math.min(govInput.index,items.length-1)):0;
  renderGovPicker();
}
function renderGovPicker() {
  const menu=document.getElementById("gov-command-menu");
  menu.innerHTML=commandMenuHtml(govInput.items,govInput.index);
  menu.hidden=false;
  document.getElementById("gov-command-toggle")?.setAttribute("aria-expanded","true");
  document.getElementById("composer-ta").setAttribute("aria-controls","gov-command-menu");
  document.getElementById("composer-ta").setAttribute("aria-activedescendant","gov-command-"+govInput.index);
  menu.querySelector(".gov-picker-row.active")?.scrollIntoView({block:"nearest"});
}
function chooseGovCommand(cmd) {
  const item=govInput.items.find(c=>c.cmd===cmd);
  if(!item)return;
  const ta=document.getElementById("composer-ta");
  ta.value=commandDraft(item);closeGovPicker();autosize(ta);paintGovInput();ta.focus();
}
/* ⌘K 命令面板选中的治理命令：先回到对话面，再把草稿填进 composer——
   只填不执行，目标 / 审计 ID 由操作员补齐后按 Enter。
   注意判据是 view 而不是 govActive()：审计台也是 gov 区（govActive 为真），
   但那时对话流不在 DOM 里，只看 govSurface 会把草稿填进隐藏的输入框。 */
function fillGovComposer(draft) {
  const view=document.getElementById("main")?.dataset.view;
  if(view!=="gov" || govSurface!=="dialog") showGovSurface("dialog");
  const ta=document.getElementById("composer-ta");
  if(!ta)return;
  ta.value=String(draft||"");
  closeGovPicker();autosize(ta);paintGovInput();ta.focus();
}
function paintGovChrome(gov) {
  const modelBtn = document.getElementById("model-btn");
  const apvBtn = document.getElementById("approval-btn");
  const plusBtn = document.getElementById("composer-open");
  const ta = document.getElementById("composer-ta");
  const tools=document.getElementById("gov-composer-tools");
  if(tools)tools.hidden=!govComposerActive();
  const security = document.getElementById("gov-security-open");
  if (security) security.hidden = !(health?.ok && health?.live && health.govSecurityReview === true);
  closeGovPicker();
  const oldMenu=document.getElementById("slash-menu");
  if(oldMenu)oldMenu.hidden=true;
  if (gov) {
    // 治理对话现在会真的调用模型：模型按钮保留（与 Chat 区双向同步），
    // 只收起 Work 专属的审批与添加内容。
    for (const el of [apvBtn, plusBtn]) if (el) el.style.display = "none";
    if (modelBtn) modelBtn.style.display = "";
    closeAddMenu();
    if (ta) {
      if (ta.dataset.govPlaceholder !== "1") {
        ta.dataset.prevPlaceholder = ta.placeholder;
        ta.dataset.govPlaceholder = "1";
      }
      ta.placeholder = GOV_PLACEHOLDER;
    }
    paintCtxRing();
    paintGovInput();
    return;
  }
  if (modelBtn) modelBtn.style.display = "";
  if (plusBtn) {
    plusBtn.style.display = "";
    plusBtn.title = "添加内容";
  }
  if (ta && ta.dataset.govPlaceholder === "1") {
    ta.placeholder = ta.dataset.prevPlaceholder || "给 FCode 发消息…";
    delete ta.dataset.govPlaceholder;
    delete ta.dataset.prevPlaceholder;
  }
}

/* 主区视图入口：只有导航动作走这里；各渲染函数是具体实现。 */
function setWorkChrome() {
  const title = document.getElementById("tb-title");
  if (title) title.textContent = "工作";
  const chips = document.getElementById("tb-chips");
  if (chips) chips.innerHTML = "";
  const badge = document.getElementById("chain-badge");
  if (badge) {
    badge.className = "chain-pill";
    badge.innerHTML = '<span class="dot"></span><span>无进行中的运行</span>';
  }
}

const MODE_ENTRY = {
  run: payload => render(payload.trace, payload.title),
  // Work 默认落地：项目/运行工作台；Chat 仍由对话列表与新对话入口进入。
  work: () => newWorkThread(),
  chat: () => newChat(),
  intake: () => renderIntake(),
  ledger: () => openLedger(),
  settings: () => openSettingsPage(),
  reviews: () => renderReviews(),
  gov: () => renderGov(),
  audit: () => renderGovAudit(),
  scheduled: () => renderScheduledPage(),
  market: () => renderMarketplace(),
};

function renderMode(mode, payload = {}) {
  // 所有导航入口都让旧页面加载失效；selectRun/select 自己已持有当日世代，
  // 通过 internalView 避免把自身误判成陈旧请求。
  if (!payload.internalView) viewGate.begin();
  closeWorkspaceMention();
  // A preview belongs to the run it was opened for: non-run views (and demo
  // traces) release the mounted document so it cannot linger as stale state.
  if (mode !== "run") previewRetainRun(null);
  if (mode !== "chat") leaveChat();
  const entry = MODE_ENTRY[mode];
  if (!entry) throw new Error(`unknown view mode: ${mode}`);
  store.mode = mode;
  const result = entry(payload);
  // 治理对话面的零模型 chrome;审计台是纯证据面,不需要命令输入框。
  paintGovChrome(mode === "gov" || mode === "audit");
  // The selected surface is known only after entry() updates the view.
  paintModelBadge();
  return result;
}

const runLabel = run => run.name || shortObjective(run.objective);

const stateClass = status =>
  status === "succeeded" ? "ok" : (status === "denied" || status === "failed") ? "bad" : "warn";
const stateText = status =>
  ({ succeeded: "成功", failed: "失败", denied: "拒绝",
     recovery_required: "待恢复", running: "运行中", stopped: "已停止" }[status] || (status || "?"));


/* ------------------------------------------------ RENDER LAYER — 工具摘要 */

function describe(observation) {
  const tool = observation.tool;
  const r = observation.result || {};
  switch (tool) {
    case "list_documents":
      return [(r.documents || []).map(d => `${d.id}(${d.unit_label}/${d.basis})`).join("  ")];
    case "read_document":
      return [`${r.period} · ${r.unit_label} · ${r.basis}`, `<span class="dim">${esc((r.body || "").slice(0, 72))}…</span>`];
    case "normalize_units":
      return [`${r.source_unit} → ${r.target_unit} ×${num(r.factor)} · 毛利 ${num(r.gross_profit_cny)} 元`];
    case "reconcile_basis":
      if (r.reconciled === false) return [`${r.period} · <span class="yel">无法桥接：${esc(r.reason || "没有公布的桥接说明")}</span>`];
      return [`${r.period} ${r.from_basis} → ${r.to_basis} · 差异 ${r.delta >= 0 ? "+" : ""}${r.delta}`, `<span class="dim">${esc(r.reason)}</span>`];
    case "check_restatement":
      return r.restated
        ? [`<span class="yel">已重述</span> ${num(r.original_gross_profit)} → ${num(r.restated_gross_profit)}（${r.delta >= 0 ? "+" : ""}${r.delta}）`, `<span class="dim">${esc(r.reason || "")}</span>`]
        : ["无重述"];
    case "calculate_margin":
      return r.computed
        ? [`2024 ${pct(r.margin_bp_2024)} · 2025 ${pct(r.margin_bp_2025)} · <span class="grn">${pp(r.change_bp)}</span>`]
        : [`<span class="red">无法计算：${esc((r.blockers || []).join("；"))}</span>`];
    case "report_blocked":
      return [`声明受阻：${esc(r.reason)}`];
    case "ls_workspace": {
      const entries = r.entries || [];
      return [`${num(entries.length)} 个文件`, `<span class="dim">${esc((entries[0] || {}).path || "空工作区")}</span>`];
    }
    case "read_file":
      return [`${esc(r.path || "")} · ${num(r.bytes)} bytes`, `<span class="dim">${esc(String(r.content || "").slice(0, 72))}…</span>`];
    case "write_file":
      return [`${esc(r.path || "")} · ${r.changed ? "已写入" : "无变化"} · ${num(r.bytes)} bytes`, `<span class="dim">sha ${esc(shortHash(r.sha256_after))}…${r.commit ? " · " + esc(r.commit) : ""}</span>`];
    case "edit_file":
      return [`${esc(r.path || "")} · 锚定替换 · ${num(r.bytes)} bytes`, `<span class="dim">sha ${esc(shortHash(r.sha256_after))}…</span>`];
    case "run_command":
      return [`${esc(r.command || "")} · 退出码 ${esc(r.exit_code)} · ${num(r.duration_ms)} ms`, `<span class="dim">${esc(String(r.output || "").split("\n")[0].slice(0, 72))}…</span>`];
    case "terminal": {
      const code = r.exit_code;
      const first = String(r.output || "").split("\n")[0].slice(0, 72);
      return [`${code === undefined || code === null ? "完成" : `退出码 ${esc(code)}`}${first ? ` · ${esc(first)}` : ""}`];
    }
    case "git_status": {
      const changes = Array.isArray(r.changes) ? r.changes : [];
      return [changes.length
        ? `${num(changes.length)} 处未提交变更${r.branch ? ` · ${esc(r.branch)}` : ""}`
        : "无未提交变更"];
    }
    case "find_files": {
      const paths = Array.isArray(r.paths) ? r.paths : [];
      return [`${num(r.count ?? paths.length)} 个匹配${r.truncated ? "（已截断）" : ""}`,
        paths.length ? `<span class="dim">${esc(paths[0])}</span>` : ""];
    }
    case "grep_workspace": {
      const matches = r.matches ?? r.results ?? r.count ?? 0;
      const n = Array.isArray(matches) ? matches.length : Number(matches) || 0;
      return [`${num(n)} 处匹配${r.truncated ? "（已截断）" : ""}`];
    }
    case "search_codebase": {
      const hits = r.files ?? r.hits ?? r.results ?? [];
      const n = Array.isArray(hits) ? hits.length : Number(hits) || 0;
      return [`${num(n)} 个命中 · ${num(r.indexed_files ?? 0)} 个文件已索引`];
    }
    case "repo_map": {
      const files = r.files ?? r.entries ?? [];
      const n = Array.isArray(files) ? files.length : Number(files) || 0;
      return [`${num(n)} 个文件 · ${num(r.symbols ?? 0)} 个顶层符号`];
    }
    case "fetch_url":
      return [`${esc(r.host || r.url || "")} · HTTP ${esc(r.status)} · ${num(r.bytes)} bytes`, `<span class="dim">${esc(r.title || r.url || "")}</span>`];
    default:
      return [esc(JSON.stringify(r))];
  }
}

/* ------------------------------------------------ RENDER LAYER — 侧栏导航 */

const labelOf = key => (SCENARIOS.find(s => s[0] === key) || [key, key])[1];
const tplTitle = key => {
  const template = templates.find(t => t.key === key);
  return template ? template.title.split("：")[0] : (TPL_FALLBACK[key] || key || "—");
};
function templateGroups() {
  const groups = new Map();
  for (const template of templates) {
    const key = template.module || "";
    if (!groups.has(key)) groups.set(key, []);
    groups.get(key).push(template);
  }
  return [...groups.entries()].map(([key, items]) => ({
    key,
    title: (modules.find(module => module.key === key) || {}).title || key || "模块",
    items,
  }));
}

const shortObjective = text => {
  const s = String(text || "").replace(/\s+/g, " ").trim();
  return s.length > 22 ? s.slice(0, 22) + "…" : s;
};

let ledgerOpen = false;
let ledgerConfirmId = null;

/* 侧栏渲染：两套结构，同一份渲染函数。
   - 工作侧栏照 Kimi Work（AppSidebar）：平坦导航 + 置顶 + Projects + 任务。
   - 对话侧栏照 kimi.com 网页版：主入口 + More 折叠 + 置顶 + Projects + 对话。
   导航条目全部走 data-open，两个面板各放一份也不会互相抢 active。 */

/* ================= Projects（运行分组，v1 单设备存储） ================= */
/* 置顶分组（Kimi 的 pinned-list），没有置顶就整段不渲染。
   运行用服务端 run.pinned（/api/runs/{id}/meta）；对话目前没有可变 meta，
   本机置顶（fa.pins），语义在文档里写明。 */
const PIN_KEY = "fa.pins";
let pins = JSON.parse(localStorage.getItem(PIN_KEY) || "[]");
const savePins = () => { try { localStorage.setItem(PIN_KEY, JSON.stringify(pins)); } catch { /* quota */ } };
const isChatPinned = id => pins.includes(id);

function toggleChatPin(threadId) {
  pins = isChatPinned(threadId) ? pins.filter(id => id !== threadId) : pins.concat(threadId);
  savePins();
  renderNav();
}

/* 侧栏动作：任务从主区 composer 发起；Projects 标题右侧的「＋」负责新建项目；
   段落折叠 = section-title-button 的 chevron（NextSidebarSection 的 collapsible）。 */
function quickStartGo(step) {
  if (step === "provider") { if (!settingsOpen) toggleSettingsPage(); return; }
  if (step === "firstRun") { newChat(); return; }
  markQuickStart("ledgerSeen");
  renderMode("ledger");
}

function clearNavActive() {
  for (const el of document.querySelectorAll(".nav-item.active")) el.classList.remove("active");
}

/* ------------------ MIXED — trace 成本回填逻辑（不改）+ 账本渲染模板 */

function openLedger() {
  leaveChat();
  if (intake.active) closeIntake(false);
  if (settingsOpen) closeSettingsPage(false);
  ledgerOpen = true;
  if (activeSession()) detachLive();
  store.key = null;
  store.trace = null;
  renderNav();
  renderTabs();
  document.getElementById("tb-title").textContent = "工作台";
  document.getElementById("tb-chips").innerHTML = "";
  const badge = document.getElementById("chain-badge");
  if (badge) {
    badge.className = "chain-pill";
    badge.innerHTML = `<span class="dot"></span><span>未加载</span>`;
  }
  const scroller = document.querySelector(".main");
  if (scroller) scroller.scrollTop = 0;
  renderLedger();
}

/* 运行轨迹一律走 API，而不是 `runs/<id>/trace.json` 这个静态路径：静态路径只在
   运行目录恰好位于 viewer 检出内（本地开发默认）时才取得到，桌面版把运行放在
   Application Support，于是重启后点开任何已结束的运行都是 404。服务端从运行目录
   读并做 jail 校验，两种部署走同一条路。 */
function runTraceUrl(runId) {
  return `/api/runs/${encodeURIComponent(runId)}/trace`;
}

async function renderLedger() {
  const main = document.getElementById("main");
  if (!main || !ledgerOpen) return;
  const epoch = viewGate.sequence;
  renderMain(`<div class="empty">统计账本…</div>`, { mode: "ledger" });
  // 旧运行 meta 里没有成本摘要：按需拉 trace 补齐（有缓存）
  const missing = runHistory.filter(run => !run.cost && run.tracePath);
  await Promise.all(missing.map(async run => {
    try {
      const response = await fetch(runTraceUrl(run.id), { cache: "no-store" });
      if (!response.ok) return;
      const trace = await response.json();
      cache.set("run:" + run.id, trace);
      const rounds = trace.rounds || [];
      for (let i = rounds.length - 1; i >= 0; i--) {
        const b = rounds[i].budget_after;
        if (b && b.calls_used !== undefined) {
          const lim = b.limits || {};
          run.cost = {
            calls: b.calls_used, reads: b.reads_used,
            costMicrousd: b.cost_used_microusd, tokens: b.tokens_used,
            maxCalls: lim.max_calls, maxCostMicrousd: lim.max_cost_microusd,
          };
          break;
        }
      }
    } catch { /* 单条失败不拖垮账本 */ }
  }));
  if (!ledgerOpen || epoch !== viewGate.sequence) return;

  const finished = runHistory.filter(run => run.status !== "running");
  const totalCost = finished.reduce((s, r) => s + ((r.cost && r.cost.costMicrousd) || 0), 0);
  const totalCalls = finished.reduce((s, r) => s + ((r.cost && r.cost.calls) || 0), 0);
  const succeeded = finished.filter(run => run.status === "succeeded").length;
  const running = runHistory.filter(run => run.status === "running").length;
  const rate = finished.length ? Math.round((succeeded / finished.length) * 100) : 0;
  const rows = runHistory.slice(0, 30).map(run => {
    const cost = run.cost ? `${num(run.cost.costMicrousd)} µUSD` : "—";
    const created = String(run.created || "").replace("T", " ").slice(5, 16);
    const confirmDelete = ledgerConfirmId === run.id;
    // 父子关系:子代理行亮"子代理"徽章;父运行行亮扇出计数。徽章本身
    // 可点:子行跳父,父行跳第一个子(数据来自轮询的 runHistory)。
    const parentId = (run.spec || {}).parent_run_id || "";
    const childRuns = runHistory.filter(r => (r.spec || {}).parent_run_id === run.id);
    const childCount = childRuns.length;
    const lineage = parentId
      ? ` <button class="led-lineage" type="button" data-led-row-jump="${esc(parentId)}" title="父运行 ${esc(parentId)} · 点击打开">子代理</button>`
      : (childCount ? ` <button class="led-lineage" type="button" data-led-row-jump="${esc(childRuns[0].id)}" title="${childCount} 个子代理运行 · 点击打开">子代理 ×${childCount}</button>` : "");
    // 来源:manual 不标(默认);scheduled/subagent 如实标注发起方
    const sourceChip = run.source === "scheduled"
      ? ` <span class="led-lineage" title="由定时任务调度器创建">排程</span>`
      : (run.source === "subagent" ? ` <span class="led-lineage" title="由父运行的 spawn 扇出创建">子代理来源</span>` : "");
    return `<tr data-led-row="${esc(run.id)}" title="${esc(run.objective)}">
      <td><span class="sdot ${run.status === "running" ? "live" : stateClass(run.status)}"></span> ${esc(stateText(run.status))}</td>
      <td class="led-name">${esc(runLabel(run))}${lineage}${sourceChip}</td>
      <td class="dim">${esc(tplTitle(run.template))}</td>
      <td class="num">${run.rounds || "—"}</td>
      <td class="num">${cost}</td>
      <td class="dim">${esc(created)}</td>
      <td><button class="a-btn${confirmDelete ? " danger" : ""}" data-led-del="${esc(run.id)}">${confirmDelete ? "确认删除？" : "删除"}</button></td>
    </tr>`;
  }).join("");

  renderMain(`
    <section class="prompt">
      <div class="prompt-kicker"><span class="kicker-label">WORKBENCH</span><span>委托账本</span></div>
      <p class="prompt-text">委托账本</p>
      <p class="prompt-note">所有委托的状态、轮次与成本。点击行打开对应运行；删除会移除运行目录，运行中不可删。</p>
    </section>
    <div class="led-stats">
      <div class="led-stat"><div class="k">委托总数</div><div class="v">${runHistory.length}</div></div>
      <div class="led-stat"><div class="k">运行中</div><div class="v">${running}</div></div>
      <div class="led-stat"><div class="k">成功率</div><div class="v">${rate}<i>%</i></div></div>
      <div class="led-stat"><div class="k">总成本</div><div class="v">${num(totalCost)}<i> µUSD</i></div></div>
      <div class="led-stat"><div class="k">总调用</div><div class="v">${num(totalCalls)}</div></div>
    </div>
    <div class="card led-card">
      <table class="led-table">
        <tr><th>状态</th><th>委托</th><th>类型</th><th>轮次</th><th>成本</th><th>创建</th><th></th></tr>
        ${rows || `<tr><td colspan="7" class="dim" style="text-align:center;padding:22px">还没有委托 — 点上方「新建委托」开始</td></tr>`}
      </table>
    </div>`, { mode: "ledger" });
  updateStatusline();
}

async function deleteRun(id) {
  try {
    const response = await fetch(`/api/runs/${encodeURIComponent(id)}`, { method: "DELETE" });
    if (!response.ok) {
      const error = await response.json().catch(() => ({}));
      throw new Error(error.error || `HTTP ${response.status}`);
    }
  } catch (error) {
    toast("删除失败：" + error.message);
    return;
  }
  const s = sessions.get(id);
  if (s) {
    setConnection(s, { type: "close" });
    if (s.es) s.es.close();
    sessions.delete(id);
  }
  if (store.sessionId === id) store.sessionId = null;
  cache.delete("run:" + id);
  if (store.key === "run:" + id) {
    store.key = null;
    store.trace = null;
    renderMode("ledger");
  } else if (ledgerOpen) {
    renderLedger();
  }
  renderTabs();
  refreshRuns({ force: true });
  toast("委托已删除");
}

function setFoot(text, cls = "") {
  const label = document.getElementById("foot-text");
  if (label) {
    label.textContent = text;
    /* 页脚是单行状态位：超长时截断，但全文必须还能拿到（悬停可看）。 */
    label.title = text;
  }
  const dotEl = document.getElementById("foot-dot");
  if (dotEl) dotEl.className = "fdot" + (cls ? " " + cls : "");
}

function closeRowMenus() {
  for (const menu of document.querySelectorAll(".row-menu")) menu.hidden = true;
}

/* ------------------------------- RENDER LAYER — 证据面板内容与事件列表 */

const {
  renderRail, renderMeters, tokenSplitHtml,
  resultConclusion, failureConclusion, renderToolDetail, resultBlockKind,
} = createRunEvidence({
  esc, pct, pp, num, shortHash, stripTags, doodleSvg, describe, lastBudget,
  EVENT_DOT, HUMAN_EVENTS, REVIEW_LABEL, ICON, FAILURE_REASONS, evExpanded,
  getRailFilter: () => railFilter,
  getRailTab: () => railTab,
  getToolContracts: () => toolContracts,
  setRailMode,
});



/* ----------------------- RENDER LAYER — 判断面 / 结论后的结构化块 */

function resultUnit(result) {
  if (result.unit) return result.unit;
  const periods = result.periods || [];
  if (periods.some(period => period && (period.gross_profit_cny !== undefined || period.revenue_cny !== undefined))) return "CNY";
  if ((result.citations || []).some(citation => citation && citation.value_cny !== undefined)) return "CNY";
  return "—";
}

const {
  reviewRunId, loadReviewProfile, reviewPanelHtml, chooseReviewDecision,
  startAppendReview, applyReviewSuggestion, syncReviewDraft, submitReview,
  waitForReviewTraceRefresh,
} = createReviewUI({
  esc, verifyChain, REVIEW_DECISIONS, REVIEW_DECISION, REVIEW_LABEL, REVIEW_COUNT_LABEL,
  store, cache, activeSession, currentRun, shownTrace, runTraceUrl, setChainBadge, toast,
});

function judgmentFactsHtml(result) {
  const periods = result.periods || [];
  const first = periods[0] || {};
  const second = periods[1] || {};
  const sources = (result.citations || [])
    .filter(citation => citation && citation.doc_id)
    .map(citation => `${citation.period ? citation.period + " " : ""}${citation.doc_id}`);
  return `<div class="judgment-facts">
    <span class="jf"><span class="jk">${esc(first.period || "FY2024")}</span><span class="jv">${pct(result.margin_bp_2024)}</span></span>
    <span class="jf"><span class="jk">${esc(second.period || "FY2025")}</span><span class="jv">${pct(result.margin_bp_2025)}</span></span>
    <span class="jf"><span class="jk">变化</span><span class="jv">${pp(result.change_bp)}</span></span>
    ${sources.length ? `<span class="judgment-source">来源 ${esc(sources.join(" · "))}</span>` : ""}
  </div>`;
}

function judgmentRowsHtml(result) {
  const comparable = result.comparable === true ? "可比" : result.comparable === false ? "不可比" : "未标注";
  const basis = result.basis || "—";
  const restatement = result.restatement_applied ? "已应用重述" : "未应用重述";
  return `<div class="judgment-rows">
    <div class="jrow"><span class="jk">可比性</span><span class="jv"><b>${esc(comparable)}</b> · 准则 ${esc(basis)} · ${esc(restatement)}</span></div>
    <div class="jrow"><span class="jk">单位/准则</span><span class="jv"><b>已归一</b> · ${esc(resultUnit(result))} · ${esc(basis)}</span></div>
  </div>`;
}

function judgmentSurfaceHtml(trace, result) {
  const citations = (result.citations || []).length;
  return `<section class="judgment" aria-label="判断面">
    <div class="judgment-head">
      <span class="judgment-kicker">JUDGMENT · 判断面</span>
      <span class="judgment-meta">${esc(result.verification || "runtime-recomputed")}${citations ? ` · ${citations} 处引用` : ""}</span>
    </div>
    ${judgmentFactsHtml(result)}
    ${judgmentRowsHtml(result)}
    <div class="judgment-block">
      <div class="jk">解释候选</div>
      <div class="j-explanations">
        <div class="j-exp">
          <div class="j-exp-head"><span class="j-exp-title">经营变化</span><span class="j-tag pending">剩余解释</span></div>
          <div class="j-exp-note">缺分产品/销量数据，无法区分价格 vs 结构</div>
        </div>
        <div class="j-exp">
          <div class="j-exp-head"><span class="j-exp-title">口径/重述</span><span class="j-tag ok">已核对 · 已排除</span></div>
        </div>
        <div class="j-exp">
          <div class="j-exp-head"><span class="j-exp-title">单位/准则</span><span class="j-tag ok">已核对 · 已排除</span></div>
        </div>
      </div>
    </div>
    <div class="judgment-block">
      <div class="jk">待判断</div>
      <ol class="j-pending">
        <li>是否接受“经营变化”</li>
        <li>是否需要补充分产品数据</li>
      </ol>
    </div>
    <div class="judgment-impact">
      <span class="jk">会影响结论</span>
      <span>分产品毛利缺失时，应保留意见</span>
    </div>
    <div class="review-profile" data-review-profile hidden></div>
    ${reviewPanelHtml(trace)}
  </section>`;
}

function failureJudgmentHtml(trace, terminal) {
  const failure = terminal.failure || {};
  const code = failure.code || String(terminal.status || "failed").toUpperCase();
  const message = failure.message || FAILURE_REASONS[failure.code] || "";
  return `<section class="judgment judgment-fail" aria-label="判断面">
    <div class="judgment-head">
      <span class="judgment-kicker">JUDGMENT · 判断面</span>
      <span class="judgment-meta">${esc(terminal.status || "failed")} · 未产出可签字结论</span>
    </div>
    <div class="judgment-fail-note">
      <span class="jk">失败依据</span>
      <code>${esc(code)}</code>
      ${message ? `<span class="jv">${esc(message)}</span>` : ""}
    </div>
    <p class="judgment-empty">失败不补解释；只记录你对失败依据的判断。</p>
    <div class="review-profile" data-review-profile hidden></div>
    ${reviewPanelHtml(trace)}
  </section>`;
}

function threadFailureHtml(trace, terminal) {
  /* 会话里的失败是一句诚实的话，不是一张判断面：状态 + 原因。
     恢复动作（追加预算/重试）由线程的动作行统一渲染，这里不重复；
     判断/复核在审计台完成，不再把治理仪式搬进对话流（Claude Code 式交互）。 */
  const failure = terminal.failure || {};
  const code = failure.code || String(terminal.status || "failed").toUpperCase();
  const message = failure.message || FAILURE_REASONS[failure.code] || "";
  return `<div class="card fail-note">
    ${goalStatusHtml(failure.goal, { compact: true })}
    <div class="fail-line">
      <span class="badge fail">${esc(terminal.status || "failed")}</span>
      <span class="code">${esc(code)}</span>
      ${message ? `<span class="msg">${esc(message)}</span>` : ""}
    </div>
  </div>`;
}

function generalResultHtml(trace, result, artifacts) {
  const plan = result.plan || {};
  const goal = result.goal && typeof result.goal === "object" ? result.goal : null;
  const passed = goalSatisfied(goal);
  const count = `${artifacts.length} 个文件`;
  // Keep the two facts apart: the runtime recomputed file state (exists,
  // bytes, hash), and the host goal gate verified the user's deliverable.
  // Only the second earns "目标已验证"; without a goal we say so.
  const badge = passed
    ? `<span class="badge pass" style="margin-left:2px">${doodleSvg("shield-check", "draw")}<span>目标已验证</span></span>`
    : `<span class="badge" style="margin-left:2px"><span>文件状态已复核</span></span>`;
  const verdict = passed
    ? `运行已成功结束；宿主校验确认用户目标已满足，${count}通过 Runtime 文件状态复核（存在、大小与哈希）。`
    : goal
      ? `运行已成功结束；${count}通过 Runtime 文件状态复核，但用户目标尚未通过宿主校验。`
      : `运行已成功结束；${count}通过 Runtime 文件状态复核（存在、大小与哈希）；未声明独立的用户目标校验。`;
  return `<div class="card result">
    <div class="card-head">
      <span class="card-title">${ICON.inkTick} 产物</span>
      ${badge}
      <span class="grow"></span>
      <span class="card-meta">${esc(result.verification || "runtime-recomputed")}</span>
    </div>
    <p class="result-answer">${verdict}</p>
    ${goalStatusHtml(result.goal)}
    <div class="metrics">
      ${artifacts.map(entry => `<div class="metric"><div class="k">${esc(entry.path)}</div><div class="v">${num(entry.bytes)} B</div></div>`).join("")}
      <div class="metric"><div class="k">计划</div><div class="v">${esc(plan.done ?? "—")}/${esc(plan.total ?? "—")}</div></div>
    </div>
  </div>`;
}

function projectRunId(trace) {
  const taskId = String(trace?.task?.id || "");
  return taskId.startsWith("task-") ? taskId.slice(5) : (activeSession()?.id || "");
}

function currentWorkTab() {
  return activeSession()?.workTab || store.workTab || "activity";
}

/* 执行线程常驻，变更/文件收进右侧扩展栏（Kimi 任务页的侧栏交互）。
   主区永远保留线程；右侧 rail 承载 Patch/文件浏览，关闭即回到 activity。 */
const PROJECT_RAIL_MODES = new Set(["changes", "files"]);

function setProjectTab(tab) {
  const session = activeSession();
  if (session) session.workTab = tab; else store.workTab = tab;
  const trace = shownTrace();
  const tabs = document.querySelector("[data-work-tabs]");
  if (tabs && trace) tabs.innerHTML = projectWork.projectTabsHtml(trace, tab);
  document.querySelectorAll("[data-work-tab]").forEach(button => {
    const selected = button.dataset.workTab === tab;
    button.classList.toggle("active", selected);
    button.setAttribute("aria-selected", String(selected));
  });
}

function renderProjectRail(trace, tab) {
  if (!trace || !PROJECT_RAIL_MODES.has(tab)) return;
  const rail = document.querySelector(".rail");
  const body = document.getElementById("rail-body");
  if (!rail || !body) return;
  setRailMode(tab);
  const count = document.getElementById("rail-count");
  if (tab === "changes") {
    const files = (trace.project?.filesChanged || []).length;
    if (count) count.textContent = files ? `${files} 个文件` : "";
    body.innerHTML = `<div class="rail-project" data-work-pane="changes">${projectWork.projectResultHtml(trace)}</div>`;
    return;
  }
  const entries = (trace.projectWorkspace?.entries || []).length;
  if (count) count.textContent = entries ? `${entries} 个文件` : "";
  body.innerHTML = `<div class="rail-project" data-work-pane="files">${trace.projectWorkspace
    ? projectWork.projectFilesHtml(trace)
    : '<div class="work-pane-empty"><b>查看任务文件</b><span>读取本次运行的隔离工作区，不会访问原目录。</span></div>'}</div>`;
}

function openProjectRail(tab) {
  const trace = shownTrace();
  if (!trace || !isProjectTrace(trace) || !PROJECT_RAIL_MODES.has(tab)) return;
  setProjectTab(tab);
  renderProjectRail(trace, tab);
  if (!railOpen) setChromeState({ rail: true });
  if (tab === "changes" && !(trace.project && trace.project.patchAvailable)) {
    loadProjectDelivery(trace).then(() => renderProjectRail(trace, tab));
  }
  if (tab === "files" && !trace.projectWorkspace) {
    loadProjectWorkspace(trace).then(() => renderProjectRail(trace, tab));
  }
}

function closeProjectRail() {
  const rail = document.querySelector(".rail");
  if (!rail || !PROJECT_RAIL_MODES.has(rail.dataset.railMode)) return false;
  setRailMode("trace");
  setProjectTab("activity");
  return true;
}

function closeRailPanel() {
  closeProjectRail();
  setChromeState({ rail: false });
}

function refreshProjectViews(trace) {
  if (!isProjectTrace(trace) || shownTrace()?.task?.id !== trace.task?.id) return;
  const active = currentWorkTab();
  const tabs = document.querySelector("[data-work-tabs]");
  if (tabs) tabs.innerHTML = projectWork.projectTabsHtml(trace, active);
  const rail = document.querySelector(".rail");
  if (rail && PROJECT_RAIL_MODES.has(rail.dataset.railMode)) {
    renderProjectRail(trace, rail.dataset.railMode);
  }
  // 交付物卡在最终回复里；project.json 是异步送达的，到了要重绘线程，
  // 否则用户只能刷新页面才看得到媒体预览。
  const session = activeSession();
  if (session && session.trace === trace) paintThread(session, trace, { live: false });
  else if (!session && store.trace === trace) paintThread(null, trace, { live: false });
  if (active === "files" && !trace.projectWorkspace) loadProjectWorkspace(trace);
}

async function loadProjectDelivery(trace) {
  // Live SSE traces often carry the project binding but not the delivery yet;
  // requiring trace.project made the 变更 tab stay empty until a reload.
  if (!isProjectTrace(trace)) return;
  const current = trace.project || {};
  if (current.patchAvailable || current.loading) return;
  const runId = projectRunId(trace);
  if (!runId) return;
  trace.project = { ...current, loading: true };
  try {
    const response = await fetch(`/api/runs/${encodeURIComponent(runId)}/project`, { cache: "no-store" });
    if (!response.ok) return;
    trace.project = { ...trace.project, ...(await response.json()) };
    refreshProjectViews(trace);
  } catch { /* The code changes remain visible in the trace and workspace. */ }
  finally { if (trace.project) delete trace.project.loading; }
}

async function loadRunDelivery(trace, runId = projectRunId(trace)) {
  if (!trace || !runId || trace.delivery?.version === "fcode.delivery/v1" || trace.deliveryLoading) return;
  trace.deliveryLoading = true;
  try {
    const response = await fetch(`/api/runs/${encodeURIComponent(runId)}/delivery`, { cache: "no-store" });
    if (!response.ok) return;
    const delivery = await response.json();
    if (delivery && delivery.version === "fcode.delivery/v1") trace.delivery = delivery;
  } catch { /* A missing view keeps the conservative trace fallback. */ }
  finally { delete trace.deliveryLoading; }
}

async function loadProjectWorkspace(trace) {
  if (!isProjectTrace(trace) || trace.projectWorkspace || trace.projectWorkspaceLoading) return;
  const runId = projectRunId(trace);
  if (!runId) return;
  trace.projectWorkspaceLoading = true;
  try {
    const response = await fetch(`/api/runs/${encodeURIComponent(runId)}/workspace`, { cache: "no-store" });
    const data = await response.json();
    if (!response.ok) throw new Error(data.error || `HTTP ${response.status}`);
    trace.projectWorkspace = data;
  } catch (error) {
    trace.projectWorkspace = { entries: [], error: error.message };
  } finally {
    delete trace.projectWorkspaceLoading;
    refreshProjectViews(trace);
  }
}

function renderHead(trace, title) {
  const task = trace.task || {};
  const heading = title || task.id || "FCode";
  document.getElementById("tb-title").textContent = heading;
  const bridge = desktopBridge();
  if (bridge && bridge.set_title) bridge.set_title(heading);
  document.getElementById("tb-chips").innerHTML = "";
}

/* RENDER LAYER — 舞台式空状态：标识、字标与提示；composer 由 setStageMode
   以单实例 appendChild 搬进 stage-dock，模板 chips 在其下。 */
function stageEmptyHtml(note = "给想法一个运行空间", opts = {}) {
  return moonshotStageHtml(note, opts);
}

/* RENDER LAYER — composer 双形态（对齐 kimi.com 的居中舞台 → 吸底节奏）。
   单实例搬运：同一个 .composer 节点在 footer 与舞台容器之间 appendChild，
   不复制第二份 DOM；事件绑定都在 composer 内部元素上，随节点走零风险。 */
function setStageMode(on) {
  const app = document.getElementById("app");
  if (!app) return;
  const composer = document.querySelector(".composer-wrap > .composer, .stage-dock > .composer");
  if (!composer) return;
  const dock = document.getElementById("stage-dock");
  const wrap = document.querySelector(".composer-wrap");
  if (on && dock && composer.parentElement !== dock) {
    dock.appendChild(composer);
  } else if (!on && wrap && composer.parentElement !== wrap) {
    wrap.appendChild(composer);
  }
  app.classList.toggle("stage-mode", !!on);
}

/* 治理首页的 composer 双形态：首页居中停靠（对齐 Kimi Work 首页），
   有了对话就吸底。与 setStageMode 同一个单实例搬运约定，不复制第二份 DOM。 */
function setGovStageMode(on) {
  const composer = document.querySelector(".composer-wrap > .composer, #gov-stage-dock > .composer");
  const wrap = document.querySelector(".composer-wrap");
  const dock = document.getElementById("gov-stage-dock");
  if (!composer || !wrap) return;
  if (on && dock && composer.parentElement !== dock) {
    dock.appendChild(composer);
  } else if (!on && composer.parentElement !== wrap) {
    wrap.appendChild(composer);
  }
  document.getElementById("app")?.classList.toggle("gov-stage-mode", !!on && !!dock);
}

/* RENDER LAYER — 阅读列会话头：标题下方一行 meta；证据面板按需打开。 */
function sessionHeadHtml(trace, title, note = "") {
  const task = trace.task || {};
  const binding = task.binding || {};
  const grant = task.model_grant || {};
  const moduleKey = binding.module || "";
  const moduleTitle = moduleKey
    ? ((modules.find(item => item.key === moduleKey) || {}).title || moduleKey)
    : "";
  const spec = binding.spec || {};
  const projectName = spec.project && spec.project.path
    ? String(spec.project.path).split("/").filter(Boolean).pop() || ""
    : "";
  // 通用能力以对话为主语：任务标题已经在用户气泡里，顶部不再重复一遍
  // 大标题与机器元数据（任务 id / grant id / 模板名）。
  const conversation = !!projectName || binding.scenario === "general-work"
    || binding.scenario === "general-research";
  if (conversation) return "";
  const meta = [
    moduleTitle,
    binding.corpus,
    task.id,
    grant.grant_id ? `${grant.grant_id} · r${grant.revision ?? ""}` : "",
    note,
  ].filter(Boolean).map(item => esc(item)).join(" · ");
  const origin = spec.origin_thread || null;
  const originChip = origin
    ? `<button class="meta-button origin-chip" type="button" data-origin-thread="${esc(origin.threadId || "")}" title="来自对话${origin.threadTitle ? "：" + esc(origin.threadTitle) : ""} · 点击跳回">来自对话${origin.threadTitle ? " · " + esc(origin.threadTitle.slice(0, 18)) : ""}</button>`
    : "";
  // 子代理谱系:子运行亮"子代理·可跳父";父运行亮扇出计数(可跳第一个子)
  const parentRunId = (binding.spec || {}).parent_run_id || "";
  const childRuns = runHistory.filter(r => (r.spec || {}).parent_run_id === task.id);
  const lineageChip = parentRunId
    ? `<button class="meta-button" type="button" data-led-row-jump="${esc(parentRunId)}" title="父运行 ${esc(parentRunId)} · 点击打开">子代理 · 父 ${esc(parentRunId.slice(-8))}</button>`
    : (childRuns.length
      ? `<button class="meta-button" type="button" data-led-row-jump="${esc(childRuns[0].id)}" title="${childRuns.length} 个子代理运行 · 点击打开">子代理 ×${childRuns.length}</button>`
      : "");
  const name = (currentRun() && currentRun().name) || task.objective || "未命名委托";
  return `<header class="session-head">
    <p class="session-kicker">${esc(title || task.id || "运行")}</p>
    <h1 class="session-title" title="${esc(name)}">${esc(name)}</h1>
    <div class="session-meta">
      <span>${meta}</span>
      ${lineageChip}
      ${originChip}
      <span class="grow"></span>
      <button class="meta-button" type="button" data-rail-open>事件 / 链验证</button>
    </div>
  </header>`;
}

function setChainBadge(check) {
  const badge = document.getElementById("chain-badge");
  badge.className = "chain-pill " + (check.ok ? "ok" : "bad");
  const shield = (check.ok && window.DOODLE_ICONS && window.DOODLE_ICONS.animated
    && window.DOODLE_ICONS.animated["shield-check"]) || "";
  badge.innerHTML = check.ok
    ? `${shield}<span>链验证通过 · ${check.events} events</span>`
    : `<span class="dot"></span><span>链断裂 · ${esc(check.reason)}</span>`;
}

function setMobileNavigation(open) {
  const app = document.getElementById("app");
  const sidebar = document.querySelector(".sidebar");
  const workspace = document.getElementById("workspace");
  const trigger = document.getElementById("workspace-menu");
  const mobile = innerWidth <= 900;
  const wasOpen = app.classList.contains("mobile-nav-open");
  const next = mobile && !!open;
  app.classList.toggle("mobile-nav-open", next);
  trigger?.setAttribute("aria-expanded", String(next));
  if (sidebar) {
    sidebar.inert = mobile && !next;
    sidebar.setAttribute("aria-hidden", String(mobile && !next));
    if (next) {
      sidebar.setAttribute("role", "dialog");
      sidebar.setAttribute("aria-modal", "true");
    } else {
      sidebar.removeAttribute("role");
      sidebar.removeAttribute("aria-modal");
    }
  }
  if (workspace) workspace.inert = next;
  if (next && !wasOpen) document.getElementById("sidebar-toggle")?.focus({ preventScroll: true });
  else if (!next && wasOpen) trigger?.focus({ preventScroll: true });
}

/* RENDER LAYER — 纯 UI 开关：侧栏折叠与证据浮层不接触运行状态。 */
let previewCollapse = () => {};
let previewRetainRun = () => {};
function setChromeState({ sidebar = null, rail = null } = {}) {
  if (rail !== null) {
    railOpen = rail;
    // The preview sidebar and the task rail share the right side; opening one
    // collapses the other so they never stack into a conflict.
    if (rail) previewCollapse();
  }
  applyChromeState({
    app: document.getElementById("app"),
    sideToggle: document.getElementById("sidebar-toggle"),
    railPanel: document.querySelector(".rail"),
    railToggle: document.getElementById("rail-toggle"),
  }, { sidebar, rail });
}

function bindToggles(root) {
  /* toggle 已改为 #main 上的事件委托（bind()），这里保留空实现以兼容旧调用 */
}

/* ============================================================ 统一任务线程
   一条线程同时服务：实时运行、历史回放、项目任务、完整研究。
   投影在 app/task-thread.js（纯函数）；这里只负责产品语言注入与 DOM 打补丁。 */

/* 线程接线（threadCtx/paintThread/patchThread/挂载模板）在 app/thread-surface.js
   （拆分切片 3b）；投影仍在 app/task-thread.js。这里只保留进入运行视图的
   render() 与回放渲染，deps 注入 app 侧渲染器。 */
const threadSurface = createThreadSurface({
  describe,
  resultConclusion, failureConclusion, resultBlockKind, renderMeters,
  judgmentSurfaceHtml, failureJudgmentHtml, threadFailureHtml, generalResultHtml,
  runActionsHtml, tplTitle, currentWorkTab,
  projectWork,
  getStore: () => store,
});
const { paintThread, threadMountHtml, projectRunHtml } = threadSurface;

async function render(trace, title) {
  const epoch = viewGate.sequence;
  const runId = store.key && store.key.startsWith("run:") ? store.key.slice(4) : "";
  if (runId) await loadRunDelivery(trace, runId);
  const check = await verifyChain(trace);
  // 验证链是异步的；期间用户可能已选了别的页面。旧 trace 不得写标题、
  // 主区、状态栏或 store。
  if (epoch !== viewGate.sequence) return;
  store.trace = trace;
  store.check = check;
  store.threadCache = new Map();
  const rounds = trace.rounds || [];
  const terminal = trace.terminal || {};

  renderHead(trace, title);
  setChainBadge(check);

  const started = (trace.events && trace.events[0] && trace.events[0].at)
    ? String(trace.events[0].at).replace("T", " ").slice(0, 19) : "";
  const events = (trace.events || []).length;
  const note = `FCode · ${rounds.length} 轮 · ${events} 个事件 · ${check.ok ? "全链验证通过" : "链验证失败"}${started ? " · " + started + "Z" : ""}`;

  const body = isProjectTrace(trace) ? projectRunHtml(trace)
    : `${threadMountHtml()}`;
  renderMain(`${sessionHeadHtml(trace, title, note)}${body}`, { mode: "run" });
  paintThread(null, trace);
  if (isProjectTrace(trace)) refreshProjectViews(trace);

  if (terminal && terminal.status) {
    loadReviewProfile(trace);
    loadProjectDelivery(trace);
  }
  if (isProjectTrace(trace) && PROJECT_RAIL_MODES.has(currentWorkTab())) {
    openProjectRail(currentWorkTab());
  }
  const replay = !(store.key && store.key.startsWith("run:"));
  const terminalStatus = terminal.status || "";
  const stateText = terminalStatus
    ? `${replay ? "只读回放 · " : ""}${terminalStatus === "succeeded" ? "运行完成" : `运行结束（${terminalStatus}）`}`
    : (replay ? "只读回放" : "运行记录");
  const tone = terminalStatus === "succeeded" ? "ok"
    : (terminalStatus === "failed" || terminalStatus === "denied") ? "bad"
      : terminalStatus ? "warn" : "";
  setFoot(`${traceModelLabel(trace) || "模型未知"} · ${stateText}`, tone);
  if (activeSession()) paintConnection(activeSession());
  renderRail(trace, check);
  updateStatusline();
}

/* -- LOGIC LAYER + RENDER SLOT — SSE/差异渲染状态机不可改；仅模板字符串可改 */

function nearMainBottom() {
  const el = document.querySelector(".main");
  return el.scrollHeight - el.scrollTop - el.clientHeight < 90;
}
function scrollMainBottom() {
  const el = document.querySelector(".main");
  el.scrollTop = el.scrollHeight;
}

/* 「跳到最新」：用户往上读历史时，新内容不该把视口拽走；反过来他得知道
   下面还有东西。胶囊只在「不在底部 + 有新内容」时出现，回到底部即消失。 */
function syncScrollLatest(unread) {
  const pill = document.getElementById("scroll-latest");
  if (!pill) return;
  const away = !nearMainBottom();
  if (unread && away) pill.dataset.unread = "1";
  if (!away) delete pill.dataset.unread;
  pill.hidden = !away;
  pill.setAttribute("aria-hidden", away ? "false" : "true");
  pill.title = pill.dataset.unread ? "有新内容 · 回到最新" : "回到最新";
}

function initScrollLatest() {
  const pill = document.getElementById("scroll-latest");
  const scroller = document.querySelector(".main");
  if (!pill || !scroller) return;
  pill.addEventListener("click", () => {
    scrollMainBottom();
    syncScrollLatest(false);
  });
  scroller.addEventListener("scroll", () => syncScrollLatest(false), { passive: true });
}

/* 实时渲染的节流阀：一帧内到达的多个 SSE 帧只重绘一次。
   事件本身已经由 applyDelta 落进 s.trace，这里只推迟「画」；
   状态机与终态判定不受影响（finishSession 仍然即时执行）。 */
const livePaintQueue = new Set();
let livePaintHandle = 0;
function cancelLiveApply(s) {
  livePaintQueue.delete(s);
}
function scheduleLiveApply(s) {
  livePaintQueue.add(s);
  if (livePaintHandle) return;
  livePaintHandle = requestAnimationFrame(() => {
    livePaintHandle = 0;
    const batch = Array.from(livePaintQueue);
    livePaintQueue.clear();
    for (const session of batch) {
      if (sessions.get(session.id) !== session || activeSession() !== session
          || session.finished || session.failed) continue;
      if (session.lastData) liveApply(session, session.lastData);
    }
  });
}

function autosize(ta) {
  ta.style.height = "auto";
  ta.style.height = Math.min(ta.scrollHeight, 132) + "px";
}

function liveShell(trace) {
  const task = trace.task || {};
  const body = isProjectTrace(trace) ? projectRunHtml(trace, { live: true }) : threadMountHtml();
  renderMain(`${sessionHeadHtml(trace, tplTitle(task.binding ? task.binding.scenario : ""), "")}${body}`, { mode: "run" });
  const session = activeSession();
  if (session) {
    session.threadCache = new Map();
    document.getElementById("main").dataset.liveRunId = session.id;
  }
}

function ingestLiveState(s, data) {
  const eventList = data.snapshot.events || [];
  const events = eventList.length;
  const announce = message => { if (activeSession() === s) toast(message); };
  const pending = data.pending || null;
  if (pending && (!s.pending || s.pending.id !== pending.id)) {
    s.pendingDeadline = Date.now() + (Number(pending.expiresIn) || 0) * 1000;
    s.deciding = null;
  }
  if (!pending) s.deciding = null;
  s.pending = pending;

  // 消息入链回执：排队中的消息一旦以 operator_message 事件落进快照，就移出排队区
  if (s.queuedMsgs && s.queuedMsgs.length) {
    const deliveredIds = new Set();
    const deliveredTexts = new Set();
    for (const e of eventList) {
      if (e.type !== "operator_message") continue;
      const d = (e.payload || {}).detail || {};
      if (d.message_id) deliveredIds.add(String(d.message_id));
      deliveredTexts.add(String(d.text || ""));
    }
    const before = s.queuedMsgs.length;
    s.queuedMsgs = s.queuedMsgs.filter(m => {
      const hit = (m.serverId && deliveredIds.has(m.serverId))
        || (!m.serverId && deliveredTexts.has(m.text));
      if (hit) m.state = "delivered";
      return !hit;
    });
    if (s.queuedMsgs.length !== before) announce("消息已入链 · 下轮生效");
  }

  // 队列权威同步：server 队列是事实源（SSE 帧携带）；在出链回执之后执行，
  // 消费竞态下最多闪现一帧，不吞掉回执提示
  if (Array.isArray(data.queue)) reconcileQueue(s, data.queue, { paint: false });

  if (s.planQueued && events > s.planQueued.events) {
    const added = eventList.slice(s.planQueued.events);
    if (added.some(e => e.type === "plan_steered")) {
      s.planQueued = null;
      announce("计划已修订");
    } else if (added.some(e => e.type === "control_rejected" && ((e.payload || {}).detail || {}).kind === "plan")) {
      s.planQueued = null;
      announce("计划指令被拒绝");
    }
  }
  if (s.budgetQueued && events > s.budgetQueued.events) {
    const added = eventList.slice(s.budgetQueued.events);
    if (added.some(e => e.type === "budget_adjusted")) {
      s.budgetQueued = null;
      announce("预算已生效");
    } else if (added.some(e => e.type === "control_rejected" && ((e.payload || {}).detail || {}).kind === "budget")) {
      s.budgetQueued = null;
      announce("预算调整被拒绝");
    }
  }

}

function liveApply(s, data) {
  const trace = data.snapshot;
  if (!trace) return;
  const stick = nearMainBottom();
  const first = document.getElementById("main")?.dataset.liveRunId !== s.id;
  s.lastError = "";
  store.trace = trace;
  store.key = "run:" + s.id;
  store.check = { ok: true, live: true, events: (trace.events || []).length };

  const scenario = trace.task && trace.task.binding ? trace.task.binding.scenario : s.template;
  renderHead(trace, tplTitle(scenario));

  if (first) {
    liveShell(trace);
    s.threadCache = new Map();
    s.eventCount = 0;
    s.resultLoaded = false;
  }

  const eventList = trace.events || [];
  const events = eventList.length;
  /* 这一帧是否带来了新事件：后面更新 s.eventCount 之前先记下来，
     「跳到最新」的未读标记要用它。 */
  const freshEvents = events !== s.eventCount;

  const pending = s.pending;
  /* 统一线程：只补丁发生变化的条目。展开状态、details open、焦点和
     用户向上查看历史的位置都由 patchThread 保留。 */
  paintThread(s, trace, { live: true });
  paintQueuedMsgs();

  if (trace.terminal && trace.terminal.status) {
    /* 终态写进链了：停止请求这个中间态作废，线程与状态条都改说真终态。 */
    if (s.stopRequested) {
      s.stopRequested = false;
      writeStopFlag(s.id, false);
    }
    if (!s.resultLoaded) {
      s.resultLoaded = true;
      loadReviewProfile(trace);
      loadProjectDelivery(trace);
      loadRunDelivery(trace, s.id).then(() => {
        if (activeSession() === s && s.trace === trace) paintThread(s, trace, { live: false });
        if (store.trace === trace) renderRail(trace, store.check);
      });
    }
  }

  if (events !== s.eventCount) {
    s.eventCount = events;
    const railBody = document.getElementById("rail-body");
    const railStick = railBody.scrollHeight - railBody.scrollTop - railBody.clientHeight < 60;
    renderRail(trace, store.check);
    if (railStick) railBody.scrollTop = railBody.scrollHeight;
  }

  if (trace.terminal && trace.terminal.status) {
    const runId = s.id;
    verifyChain(trace).then(check => {
      if (sessions.get(runId) !== s || activeSession() !== s || store.key !== "run:" + runId || store.trace !== trace) return;
      store.check = check;
      setChainBadge(check);
      renderRail(trace, check);
    });
  } else {
    const badge = document.getElementById("chain-badge");
    badge.className = "chain-pill";
    badge.innerHTML = `<span class="dot" style="background:var(--accent)"></span><span>签名中 · ${events} 个事件</span>`;
  }

  const chip = document.getElementById("run-chip-text");
  if (chip) {
    const rounds = (trace.rounds || []).length;
    /* 停止请求已发出、终态还没到：状态条不许退回「运行中」。 */
    chip.textContent = s.stopRequested && !(trace.terminal && trace.terminal.status)
      ? "已请求停止"
      : pending
        ? `等待授权${rounds ? " · 第 " + rounds + " 轮" : ""}`
        : (rounds ? `运行中 · 第 ${rounds} 轮` : "运行中");
  }

  if (stick) scrollMainBottom();
  /* 贴底时保持贴底；不贴底时给「跳到最新」标上未读，不打断阅读。 */
  syncScrollLatest(!stick && freshEvents);
  paintConnection(s);
  updateStatusline();
}

function catalogModelLabel(key) {
  if (!key) return "";
  const entry = modelCatalog.find(model => model.key === key);
  if (!entry) return key;
  if (entry.key === "mock") return "mock";
  return String(entry.model || entry.label || key);
}

/* 运行事实优先：trace.model → 本次运行已确认的选择。绝不在这里读取
   用户“下一次运行”的新选择，否则历史运行会被改写成另一个模型。 */
function sessionModelLabel(s) {
  if (!s) return "";
  return resolveModelLabel({
    trace: s.trace,
    runModel: catalogModelLabel(s.confirmedModel),
  });
}

function composerFooterText(running) {
  if (!health || !health.live) return "离线 · 只读回放";
  const s = activeSession();
  if (running) {
    const label = sessionModelLabel(s);
    return `${label ? label + " · " : ""}运行中`;
  }
  if (s) {
    const label = sessionModelLabel(s);
    const status = (s.trace && s.trace.terminal && s.trace.terminal.status)
      || (s.failed ? "failed" : "");
    const state = status
      ? `运行${status === "succeeded" ? "完成" : `结束（${status}）`}`
      : (s.finished ? "已结束" : "可运行");
    return `${label ? label + " · " : ""}${state}`;
  }
  const trace = shownTrace();
  if (trace) {
    const label = traceModelLabel(trace) || "模型未知";
    return `${label} · ${store.key && store.key.startsWith("run:") ? "运行记录" : "只读回放"}`;
  }
  const selected = catalogModelLabel(modelChoice.key);
  return `${selected ? selected + " · " : ""}可运行`;
}

/* 上下文容量圆圈：tokens_used / max_tokens，超过 60% 变黄、85% 变红。 */
function paintCtxRing() {
  const ring = document.getElementById("ctx-ring");
  if (!ring) return;
  if (govActive()) { ring.style.display="none";return; }
  // 聊天线程有自己的预算：先读 chat.current.budget（服务端 thread_view 带回），
  // 没有再回落到运行 trace 的 budget_after。
  let budget = null;
  if (chat.active && chat.current && chat.current.budget) {
    const chatBudget = chat.current.budget;
    if (chatBudget.tokens_used !== undefined
        && chatBudget.limits && chatBudget.limits.max_tokens) {
      budget = chatBudget;
    }
  }
  if (!budget) {
    // 从当前展示的 trace（回放或 live）取最新 budget_after
    const trace = shownTrace() || (activeSession() && activeSession().trace) || null;
    const rounds = trace ? (trace.rounds || []) : [];
    for (let i = rounds.length - 1; i >= 0; i--) {
      const b = (rounds[i].budget_after || {});
      if (b.tokens_used !== undefined && b.limits && b.limits.max_tokens) {
        budget = b;
        break;
      }
    }
  }
  if (!budget) {
    ring.style.display = "none";
    return;
  }
  const used = budget.tokens_used || 0;
  const max = budget.limits.max_tokens || 1;
  const pct = Math.min(100, Math.round((used / max) * 100));
  const circumference = 2 * Math.PI * 7;
  const arc = ring.querySelector(".ctx-arc");
  if (arc) arc.setAttribute("stroke-dasharray", `${(pct / 100) * circumference} ${circumference}`);
  // 圈内不写数字；百分比只留在悬停提示与无障碍标签里。
  ring.title = `上下文容量 ${pct}%`;
  ring.setAttribute("aria-label", `上下文容量 ${pct}%`);
  ring.classList.toggle("warn", pct >= 60 && pct < 85);
  ring.classList.toggle("danger", pct >= 85);
  ring.style.display = "";
}

function setComposerRunning(running) {
  const ta = document.getElementById("composer-ta");
  const btn = document.getElementById("send");
  const chip = document.getElementById("run-chip");
  if (!btn || !ta) return;
  if (running) {
    chip.hidden = false;
    document.getElementById("run-chip-text").textContent = "运行中";
    btn.disabled = false;
    btn.title = "发送消息 · 下一轮交给 agent";
    btn.setAttribute("aria-label", "发送排队消息");
    btn.innerHTML = `<span data-doodle="arrow-up"></span>`;
    hydrateDoodles(btn);
    ta.disabled = false;
    ta.placeholder = "运行中 — 直接输入，消息将排队并在下一轮交给 agent（⌘. 停止）";
  } else {
    chip.hidden = true;
    btn.title = "发送任务";
    btn.setAttribute("aria-label", "发送任务");
    btn.innerHTML = `<span data-doodle="arrow-up"></span>`;
    hydrateDoodles(btn);
    const enabled = !!(health && health.live);
    btn.disabled = !enabled;
    ta.disabled = !enabled;
    // 恢复任务模式的占位符（消息模式会覆盖它）。模板 objective 不再充当
    // 占位语——运行结束后用户面对的是对话，不是模板说明书。
    ta.placeholder = attach.project.projectId
      ? `在「${attach.project.name || "项目"}」中继续要做什么？`
      : "给 FCode 发消息…";
  }
  const s = activeSession();
  const status = s && s.trace && s.trace.terminal && s.trace.terminal.status;
  const tone = running ? "live"
    : status === "succeeded" ? "ok"
      : (status === "failed" || status === "denied") ? "bad"
        : status ? "warn"
          : (health && health.live ? "ok" : "");
  setFoot(composerFooterText(running), tone);
  if (zkComposer) zkComposer.sync();
}

/* ------------------------ MIXED — 审批状态逻辑（不改）+ 审批卡接线
   审批卡纯渲染（动词映射 / diff / 影响区）已迁入 app/approval-card.js
   （拆分切片 3a）；这里只剩会话侧的接线。 */

/* 审批决定/问题回答/计划与预算指令在 app/run-actions.js（拆分切片 3c）；
   这里经工厂接线，注入会话读取、线程补丁与 toast。 */
const {
  paintApproval, answerQuestion, decideApproval,
  paintPlan, paintBudget, queuePlan, queueBudget,
} = createRunActions({
  activeSession, paintThread, toast,
  fetchImpl: (...args) => fetch(...args),
});

/* 会话生命周期与运行流连接在 app/live-sessions.js（拆分切片 3d）；
   liveApply 状态机仍在本文件（SSE 差异渲染不可改），经 deps 注入。 */
const {
  createSession, tabTitle, openLive,
  hideConnectionStatus, paintConnection, setConnection,
  applyDelta, attachStream, stashSessionUpdate, repaintSession,
  finishSession, detachLive, closeSessionTab,
} = createLiveSessions({
  sessions, store, cache, viewGate,
  activeSession,
  // 以下在接线点之后定义(const 解构),用箭头延迟读取
  leaveChat: (...args) => leaveChat(...args),
  renderNav: (...args) => renderNav(...args),
  renderTabs, renderMain, render, refreshRuns,
  liveApply, liveShell, ingestLiveState, scheduleLiveApply, cancelLiveApply,
  paintThread, paintApproval, paintQueuedMsgs,
  setComposerRunning, toast,
  notify: (...a) => notify(...a),
  updateStatusline, shownTrace, openReport,
  loadReviewProfile, loadProjectDelivery,
  verifyChain, setChainBadge, renderRail,
  shortObjective, tplTitle,
  setLedgerOpen: value => { ledgerOpen = value; },
  retainPreview: id => previewRetainRun(id),
});

function renderTabs() {
  const bar = document.getElementById("tabs");
  if (!bar) return;
  const items = [...sessions.values()];
  bar.hidden = items.length === 0;
  bar.innerHTML = items.map(s => {
    const active = activeSession() === s && store.key === "run:" + s.id;
    const status = s.failed ? "bad"
      : s.finished ? (((s.trace || {}).terminal || {}).status === "succeeded" ? "ok" : "bad")
      : "live";
    return `<div class="tab${active ? " active" : ""}" data-tab="${esc(s.id)}" title="${esc(s.objective || "")}">
      <span class="tdot ${status}"></span>
      <span class="tlabel">${esc(tabTitle(s))}</span>
      <button class="tx" data-tabclose="${esc(s.id)}" title="关闭标签">×</button>
    </div>`;
  }).join("");
}

/* ------------------------------- 委托入口（app/intake.js，拆分切片 4a）
   intake 会话状态、clarifier 往返、草稿与偏好都在模块里；app 侧 let
   （health/tplKey/approvalMode/modelChoice/modelBudget/settingsOpen）
   经 getter 注入，attach 与会话动作按引用/函数注入。 */
const {
  intake, renderIntake, startIntake, closeIntake,
  intakeChoose, intakeFreeText, intakeBack, startIntakeRun,
} = createIntake({
  APPROVAL_MODES, store, attach,
  approvalTitle,
  isGeneralTemplate: (...a) => isGeneralTemplate(...a),
  renderAttachPanel: (...a) => renderAttachPanel(...a),
  delegationSpecExtras: (...a) => delegationSpecExtras(...a),
  clearProjectContext,
  autosize, hydrateDoodles, renderMode, renderMain, stageEmptyHtml,
  select, activeSession, openLive, refreshRuns, setComposerRunning, toast,
  getHealth: () => health,
  getTemplates: () => templates,
  getTplKey: () => tplKey,
  getApprovalMode: () => approvalMode,
  getModelChoice: () => modelChoice,
  getModelCatalog: () => modelCatalog,
  getModelBudget: () => modelBudget,
  setModelBudget: value => { modelBudget = value; },
  getFastMode: () => fastMode,
  getComputerUseMode: () => computerUseMode,
  getVisionMode: () => visionMode,
  getSettingsOpen: () => settingsOpen,
  closeSettingsPage: (...a) => closeSettingsPage(...a),
  leaveChat: (...args) => leaveChat(...args),
  fetchImpl: (...args) => fetch(...args),
});

/* 输入框统一入口：S1 分态后 dispatch 只查模式表（core/composer-mode.js），
   intake/chat/running 三类判据不再散布在提交路径里。 */
const COMPOSER_SUBMIT = {
  intake: () => {
    const ta = document.getElementById("composer-ta");
    const text = (ta.value || "").trim();
    if (!text) { toast("先选一个选项，或在下方描述你的需求"); return; }
    ta.value = "";
    autosize(ta);
    return intakeFreeText(text);
  },
  /* G1 治理台：斜杠命令仍走零模型命令流；自由文本交给治理对话——
     模型可对话与提案，发起审计仍需操作员在提案卡上确认。 */
  gov: () => {
    if(!govComposerActive())return;
    if(govChat.streaming){toast("正在生成，点击发送键可停止");return;}
    const ta=document.getElementById("composer-ta");
    const text=ta.value.trim();
    const check=govComposerCheck(text);
    if(!check.ok){paintGovInput();toast(check.hint);return;}
    if(!(health && health.live)){toast("治理服务未连接");return;}
    govInput.history.push(text);
    if(govInput.history.length>50)govInput.history.shift();
    govInput.historyIndex=-1;
    closeGovPicker();
    if(check.mode==="chat"){
      ta.value="";autosize(ta);paintGovInput();
      sendGovChat(text);
      return;
    }
    ta.value=text;
    if(text==="/help"){ta.value="";autosize(ta);showGovPicker(true);paintGovInput();return;}
    runSlash(text.split(/\s+/)[0].slice(1));
    paintGovInput();
  },
  chat: () => sendChatFromComposer(),
  running: () => sendOperatorMessage(),
  work: () => sendTask(),
};

function composerSubmit() {
  closeWorkspaceMention();
  const s = activeSession();
  const mode = composerMode({
    intakeActive: intake.active,
    govActive: ["gov", "audit"].includes(document.getElementById("main")?.dataset.view),
    chatActive: chat.active,
    sessionRunning: !!(s && s.running && !s.finished),
  });
  return COMPOSER_SUBMIT[mode]();
}

/* 运行中插话：入队渲染在排队面板，入链后由 snapshot 事件确认并移出队列 */
async function sendOperatorMessage(delivery = "queue") {
  const s = activeSession();
  if (!s || !s.running || s.finished) return;
  const ta = document.getElementById("composer-ta");
  const text = (ta.value || "").trim();
  if (!text) return;
  ta.value = "";
  autosize(ta);
  const msg = { id: queueMsgId(), text, state: "queued" };
  s.queuedMsgs.push(msg);
  paintQueuedMsgs();
  try {
    const response = await fetch(`/api/runs/${encodeURIComponent(s.id)}/messages`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ text }),
    });
    if (!response.ok) {
      const error = await response.json().catch(() => ({}));
      throw new Error(error.error || `HTTP ${response.status}`);
    }
    const data = await response.json().catch(() => ({}));
    if (data.messageId) msg.serverId = data.messageId;
    // ZCode followup 投递：delivery === 'steer' 时入队后立即走真实 /steer 插话。
    // 运行恰好结束时 steer 可能未被接受：保留原队列消息并如实提示，不伪装成已插话。
    if (delivery === "steer" && msg.serverId && msg.state === "queued" && s.running && !s.finished) {
      if (await queueCommand("steer", msg)) {
        const list = s.queuedMsgs;
        const i = list.indexOf(msg);
        if (i > 0) { list.splice(i, 1); list.unshift(msg); }
        msg.steered = true;
        toast("已插话 · 下一轮优先处理");
      } else {
        toast("插话未生效，消息仍保留在队列中");
      }
    }
    paintQueuedMsgs();
  } catch (error) {
    msg.state = "failed";
    msg.error = error.message;
    paintQueuedMsgs();
    toast("消息未送达：" + error.message);
  }
}

let queueMsgSeq = 0;
function queueMsgId() {
  queueMsgSeq += 1;
  return `q${Date.now().toString(36)}-${queueMsgSeq}`;
}

/* 排队面板（对照本机 Kimi 3.2.27 的 message-queue）：序号、折叠托盘、
   详情浮层、hover 操作、拖动/键盘调序。HTML 由 queue-panel.js 纯渲染，
   服务端队列仍是顺序的事实源，移动成功后由 SSE 再次权威同步。 */
function paintQueuedMsgs() {
  const slot = document.getElementById("queued-slot");
  if (!slot) return;
  const s = activeSession();
  const msgs = s && s.queuedMsgs ? s.queuedMsgs : [];
  slot.innerHTML = queuePanelHtml(msgs, {
    collapsed: !!(s && s.queueCollapsed),
    editingId: s ? s.queueEditingId : "",
    detailId: s ? s.queueDetailId : "",
    running: !!(s && s.running),
    finished: !!(s && s.finished),
  }, esc);
  const editing = slot.querySelector(".q-edit");
  if (editing) { editing.focus(); editing.setSelectionRange(editing.value.length, editing.value.length); }
}

/* 队列管理指令：全部走 server 端点，server 侧队列才是生效顺序的事实源 */
async function queueCommand(op, msg, newText, extra = {}) {
  const s = activeSession();
  if (!s || !msg) return false;
  if (op === "steer" && !msg.serverId) { toast("这条消息还在发送中，稍后再插话"); return false; }
  try {
    const response = await fetch(`/api/runs/${encodeURIComponent(s.id)}/${op === "steer" ? "steer" : "queue"}`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(op === "steer"
        ? { messageId: msg.serverId }
        : { op, messageId: msg.serverId, text: newText, ...extra }),
    });
    if (!response.ok) {
      const error = await response.json().catch(() => ({}));
      throw new Error(error.error || `HTTP ${response.status}`);
    }
    return true;
  } catch (error) {
    toast("队列操作未送达：" + error.message);
    return false;
  }
}

/* 队列权威同步：server 队列是事实源。已确认条目（有 serverId）以 server 为准
   （文本 / steer 标记 / 存在性——被其他客户端删除或已消费的不再留在面板）；
   server 有而本地没有的是别的客户端（或 API）入队的项，收编进本地面板；
   本地尚无 serverId 的条目是 POST 在途，先按文本认领再乐观保留。 */
function reconcileQueue(s, serverQueue, { paint = true } = {}) {
  if (!s) return;
  if (!Array.isArray(s.queuedMsgs)) s.queuedMsgs = [];
  const serverIds = new Set(serverQueue.map(item => item && item.id).filter(Boolean));
  for (const item of serverQueue) {
    if (!item || !item.id) continue;
    let local = s.queuedMsgs.find(m => m.serverId === item.id);
    if (!local) {
      // POST 在途（还没有 serverId）的同文本条目直接认领，避免重复
      local = s.queuedMsgs.find(m => !m.serverId && m.state === "queued" && m.text === item.text);
    }
    if (local) {
      local.serverId = item.id;
      local.text = String(item.text || "");
      local.steered = !!item.steered;
      if (local.state !== "queued") local.state = "queued";
      local.error = "";
    } else {
      s.queuedMsgs.push({
        id: queueMsgId(),
        serverId: item.id,
        text: String(item.text || ""),
        steered: !!item.steered,
        state: "queued",
      });
    }
  }
  s.queuedMsgs = s.queuedMsgs.filter(m => !m.serverId || serverIds.has(m.serverId));
  if (paint) paintQueuedMsgs();
}

function findQueuedMsg(el) {
  const item = el.closest("[data-mid]");
  const s = activeSession();
  if (!item || !s) return null;
  return (s.queuedMsgs || []).find(m => m.id === item.dataset.mid) || null;
}

function focusQueueItem(id) {
  const selector = typeof CSS !== "undefined" && CSS.escape
    ? `[data-mid="${CSS.escape(id)}"]`
    : `[data-mid="${String(id).replace(/"/g, '\\"')}"]`;
  const item = document.querySelector(selector);
  if (item) item.focus({ preventScroll: true });
}

async function reorderQueued(s, msg, delta) {
  const result = queueMove(s.queuedMsgs, msg.id, delta);
  if (!result.moved) return false;
  const op = delta < 0 ? "moveUp" : "moveDown";
  if (msg.serverId && !(await queueCommand(op, msg))) return false;
  s.queuedMsgs = result.list;
  paintQueuedMsgs();
  focusQueueItem(msg.id);
  return true;
}

async function reorderQueuedTo(s, msg, toIndex) {
  const result = queueMoveTo(s.queuedMsgs, msg.id, toIndex);
  if (!result.moved) return false;
  if (msg.serverId && !(await queueCommand("moveTo", msg, null, { toIndex: result.to }))) return false;
  s.queuedMsgs = result.list;
  paintQueuedMsgs();
  focusQueueItem(msg.id);
  return true;
}

function handleQueueAction(button) {
  const act = button.dataset.qAct;
  const s = activeSession();
  if (!s) return;
  if (act === "toggle") {
    s.queueCollapsed = !s.queueCollapsed;
    if (s.queueCollapsed) s.queueDetailId = null;
    paintQueuedMsgs();
    return;
  }
  const msg = findQueuedMsg(button);
  if (!msg) return;
  if (act === "drag") return; // HTML5 drag is handled by the slot-level listeners.
  if (act === "detail") {
    s.queueDetailId = s.queueDetailId === msg.id ? null : msg.id;
    paintQueuedMsgs();
    return;
  }
  if (act === "close-detail") { s.queueDetailId = null; paintQueuedMsgs(); return; }
  if (act === "edit") { s.queueEditingId = msg.id; s.queueDetailId = null; paintQueuedMsgs(); return; }
  if (act === "cancel") { s.queueEditingId = null; paintQueuedMsgs(); return; }
  if (act === "save") { saveQueueEdit(s, msg); return; }
  if (act === "refill") {
    const ta = document.getElementById("composer-ta");
    ta.value = msg.text;
    autosize(ta);
    ta.focus();
    s.queuedMsgs = s.queuedMsgs.filter(m => m.id !== msg.id);
    if (s.queueDetailId === msg.id) s.queueDetailId = null;
    paintQueuedMsgs();
    return;
  }
  if (act === "remove") {
    (async () => {
      if (msg.serverId && !(await queueCommand("remove", msg))) return;
      s.queuedMsgs = s.queuedMsgs.filter(m => m.id !== msg.id);
      if (s.queueDetailId === msg.id) s.queueDetailId = null;
      paintQueuedMsgs();
    })();
    return;
  }
  if (act === "moveup" || act === "movedown") {
    reorderQueued(s, msg, act === "moveup" ? -1 : 1);
    return;
  }
  if (act === "steer") {
    (async () => {
      if (!(await queueCommand("steer", msg))) return;
      const list = s.queuedMsgs;
      const i = list.indexOf(msg);
      if (i > 0) { list.splice(i, 1); list.unshift(msg); }
      msg.steered = true;
      paintQueuedMsgs();
      toast("已插话 · 下一轮优先处理");
    })();
  }
}

function saveQueueEdit(s, msg) {
  const item = document.querySelector(`[data-mid="${CSS.escape(msg.id)}"]`);
  const input = item ? item.querySelector(".q-edit") : null;
  const text = (input ? input.value : "").trim();
  if (!text) { toast("内容不能为空"); return; }
  (async () => {
    if (msg.serverId && !(await queueCommand("edit", msg, text))) return;
    msg.text = text;
    s.queueEditingId = null;
    paintQueuedMsgs();
  })();
}

async function sendTask() {
  const ta = document.getElementById("composer-ta");
  const text = (ta.value || "").trim();
  if (!text) { toast("先描述要完成的任务"); return; }
  if (!health || !health.live) {
    toast("回放模式：用 python3 viewer/server.py 启动后才能派任务");
    return;
  }
  // 三分流：chat / clarify / work。高置信度输入本地即时分流；残余的低置信
  // 桶先问 /api/intake/route（服务端可选语义分类器，默认关闭），服务不可用
  // 时退回 clarify——歧义输入永远不会因为一次故障自动变成 Run。
  const context = {
    has_project: Boolean((attach.project?.path || "").trim()),
    recent_work_thread: Boolean(activeSession()?.id),
  };
  let plan = routeIntent(text, context);
  if (plan.certainty === "low") {
    const remote = await askIntentRoute(text, context);
    if (remote && remote.decision) {
      plan = { route: remote.decision.route, via: remote.decision.via,
               reason: remote.decision.reason, certainty: "model" };
    } else if (remote === null) {
      plan = { route: "clarify", via: "fallback",
               reason: "route-service-unavailable", certainty: "low" };
    }
  }
  if (plan.route === "chat") {
    // 问候、问答与歧义输入不能创建 Run。复用真实 chat 流回答，而不是伪造回复。
    newChat();
    const chatInput = document.getElementById("composer-ta");
    chatInput.value = text;
    autosize(chatInput);
    return sendChatFromComposer();
  }
  ta.value = "";
  autosize(ta);
  // work 直接开跑（保住既有体验）；clarify 停在任务确认页，等操作员放行。
  startIntake(text, null, { direct: plan.route === "work" && isGeneralTemplate() });
}

async function askIntentRoute(text, context) {
  try {
    const response = await fetch("/api/intake/route", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ message: text, context, classify: true }),
    });
    if (!response.ok) return null;
    return await response.json();
  } catch {
    return null;
  }
}

async function stopRun() {
  const s = activeSession();
  if (!s || !s.running) return;
  const chip = document.getElementById("run-chip-text");
  chip.textContent = "正在发送停止请求…";
  try {
    const response = await fetch(`/api/runs/${encodeURIComponent(s.id)}/stop`, { method: "POST" });
    if (!response.ok) {
      let detail = "";
      try {
        const payload = await response.json();
        detail = payload.error?.message || payload.error || payload.detail || "";
      } catch { /* A non-JSON error response still has a useful HTTP status. */ }
      throw new Error(detail || `HTTP ${response.status}`);
    }
    /* 主机接受了请求，但运行还在跑：此刻只能说「已请求停止」。
       不记下来的话，下一帧 SSE 会把状态条写回「运行中」，这条事实就丢了。 */
    s.stopRequested = true;
    writeStopFlag(s.id, true);
    chip.textContent = "已请求停止";
    if (s.trace) paintThread(s, s.trace, { live: true });
    toast("停止请求已发送，运行会在轮次边界停下");
  } catch (error) {
    if (s.running) chip.textContent = "运行中";
    toast(`停止失败：${error.message || "网络错误"}`);
  }
}


let runSignature = "";

/* 串行轮询 + 世代号：旧响应后到不会把侧栏回滚到旧列表。 */
const runsPoller = createRunsPoller({
  canFetch: () => !!(health && health.live),
  fetchRuns: () => fetch("/api/runs", { cache: "no-store" }).then(r => r.json()),
  apply: next => {
    // 只在有变化时重绘：轮询 2.5s 一次，但不能打断重命名/悬停等本地状态
    const signature = next.map(run => [
      run.id, run.status, run.rounds, run.name, run.pinned ? 1 : 0,
      run.projectId || "",
      run.attention || "",
      (run.cost && run.cost.costMicrousd) || 0,
    ].join(":")).join("|");
    if (signature === runSignature) return;
    runSignature = signature;
    runHistory = next;
    renderNav();
  },
});

function refreshRuns(options) {
  return runsPoller(options);
}

async function postJson(path, payload) {
  const response = await fetch(path, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
  const data = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(data.error || `HTTP ${response.status}`);
  return data;
}

async function loadProjects() {
  try {
    const data = await fetch("/api/projects", { cache: "no-store" }).then(r => r.json());
    projects = Array.isArray(data.projects) ? data.projects : [];
  } catch {
    projects = [];
  }
  renderProjects();
}

/* Work 项目归属：新 run 在建时写入 binding，事后移动只改 meta（与 pin/rename 同级）。 */
async function assignRunProjectApi(runId, projectId) {
  try {
    const response = await fetch(`/api/runs/${encodeURIComponent(runId)}/project`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ projectId: projectId || "" }),
    });
    const data = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(data.error || `HTTP ${response.status}`);
    await refreshRuns({ force: true });
    renderProjects();
    renderRuns();
    toast(projectId ? "已移动到项目" : "已移出项目");
  } catch (error) {
    toast("移动失败：" + error.message);
  }
}

function setTemplate(key) {
  tplKey = key;
  // 占位语只由舞台/项目上下文决定。此前这里会把模板 objective 写进
  // placeholder，异步模板加载晚到时会把项目提示覆盖掉（E2E 归档用例
  // 抓到的真实竞态），Kimi 的 composer 也不会随模板改提示。
  if (attach.open) renderAttachPanel();
  refreshAttachData();
}

function approvalTitle(mode = approvalMode) {
  const found = APPROVAL_MODES.find(([key]) => key === mode);
  return found ? found[1] : "关键审批";
}

function setApprovalMode(mode) {
  if (!APPROVAL_MODES.some(([key]) => key === mode)) return;
  approvalMode = mode;
  localStorage.setItem("fa.approval", mode);
  const label = document.getElementById("approval-label");
  if (label) label.textContent = approvalTitle();
  renderApprovalMenu();
  syncSettings();
}

const APPROVAL_ICONS = { consequential: "key", all: "lock", off: "circle" };

function renderApprovalMenu() {
  const menu = document.getElementById("approval-menu");
  if (!menu) return;
  menu.innerHTML = APPROVAL_MODES.map(([key, title, desc]) => {
    const selected = key === approvalMode;
    return `<button class="tpl-item apv-item${selected ? " active" : ""}" data-approval-mode="${esc(key)}" role="menuitemradio" aria-checked="${selected}">
    <span class="apv-ic">${ICON[APPROVAL_ICONS[key]] || ICON.circle}</span>
    <span class="apv-copy"><span class="t">${esc(title)}</span><span class="d">${esc(desc)}</span></span>
    ${selected ? `<span class="apv-check">${ICON.check}</span>` : ""}
  </button>`;
  }).join("") + `<div class="tpl-note">${chat.active
    ? "当前对话从下一条消息起使用此档位；正在生成的回答不变。只读操作始终可用，权限门控与预算仍然生效。"
    : "审批只发生在轮次边界，不打断工具执行；拒绝会终止运行并写入签名链。档位对新任务生效。"}</div>`;
}

/* 审批菜单默认向上；舞台态 composer 偏上时上方放不下，改向下展开。
   量的是实际高度与顶栏下缘，不猜菜单尺寸。 */
function placeApprovalMenu() {
  const menu = document.getElementById("approval-menu");
  const box = document.getElementById("composer-box");
  if (!menu || !box || menu.hidden) return;
  const topbar = document.querySelector(".topbar");
  const ceiling = topbar ? topbar.getBoundingClientRect().bottom + 8 : 8;
  menu.style.top = "";
  menu.style.bottom = "";
  menu.style.transformOrigin = "";
  const m = menu.getBoundingClientRect();
  const b = box.getBoundingClientRect();
  if (b.top - m.height - 8 < ceiling) {
    menu.style.top = "calc(100% + 8px)";
    menu.style.bottom = "auto";
    menu.style.transformOrigin = "top left";
  }
}

/* 模型选择器与“+”附加面板（app/composer-panel.js，拆分切片 4c）。
   状态本体（attach/chat/chatModelChoice/modelChoice）按引用注入，
   let 型目录经 getter 注入。 */
const {
  saveModelChoice, adoptDefaultWorkModel, liveRunEffortLabel, paintModelBadge,
  isGeneralTemplate, effectiveDraftBudget, renderAttachPanel, refreshAttachData,
  readAttachBudgetInputs, delegationSpecExtras, placeModelMenu, renderModelMenu,
} = createComposerPanel({
  attach, chat, chatModelChoice, saveChatModelChoice,
  isChatModelContext: () => chat.active || govComposerActive(),
  EFFORT_LEVELS, EFFORT_LABEL,
  templateGroups, projectWork, sessionModelLabel, activeSession,
  renderIntake,
  getIntake: () => intake,
  getHealth: () => health,
  getTemplates: () => templates,
  getTplKey: () => tplKey,
  getModelCatalog: () => modelCatalog,
  getModelChoice: () => modelChoice,
  getModelBudget: () => modelBudget,
  setModelBudget: value => { modelBudget = value; },
  getFastMode: () => fastMode,
  setFastMode,
  getComputerUseMode: () => computerUseMode,
  setComputerUseMode: value => { computerUseMode = value; },
  getVisionMode: () => visionMode,
  setVisionMode: value => { visionMode = value; },
  getChatModels: () => chatModels,
  fetchImpl: (...args) => fetch(...args),
});

/* 打开委托模型卡片时重新拉一次 /api/models：设置页改了 chat-config.json
   （加/删端点、补密钥）之后，卡片要立刻反映出来，不必刷新整页。
   与对话菜单的 loadChatModels() 同构：只有目录真的变了才重绘，
   避免后台刷新打断正在选档的操作。 */
async function refreshWorkModelCatalog() {
  if (!health || !health.live) return false;
  try {
    const data = await fetch("/api/models", { cache: "no-store" }).then(r => r.ok ? r.json() : null);
    if (!data || !Array.isArray(data.models)) return false;
    const changed = JSON.stringify(modelCatalog) !== JSON.stringify(data.models);
    modelCatalog = data.models;
    sharedModelDefault = typeof data.default === "string" ? data.default : "";
    if (changed) {
      adoptDefaultWorkModel(data.default);
      paintModelBadge();
    }
    return changed;
  } catch {
    return false;
  }
}

async function initLive() {
  setApprovalMode(approvalMode);
  try {
    health = await fetch("/api/health", { cache: "no-store" }).then(r => r.json());
  } catch {
    health = { ok: false, live: false, runtimeError: "静态托管模式：没有本地 API" };
  }
  if (health.live) {
    try {
      const data = await fetch("/api/modules", { cache: "no-store" }).then(r => r.ok ? r.json() : null);
      if (data && Array.isArray(data.modules)) modules = data.modules;
    } catch {
      modules = [];
    }
    try {
      templates = await fetch("/api/templates", { cache: "no-store" }).then(r => r.json());
    } catch {
      templates = [];
    }
    if (!templates.length) health.live = false;
    try {
      const data = await fetch("/api/models", { cache: "no-store" }).then(r => r.ok ? r.json() : null);
      modelCatalog = data && Array.isArray(data.models) ? data.models : [];
      sharedModelDefault = data && typeof data.default === "string" ? data.default : "";
      adoptDefaultWorkModel(data && data.default);
    } catch {
      modelCatalog = [];
      sharedModelDefault = "";
    }
  }
  if (!health.live) {
    const ta = document.getElementById("composer-ta");
    ta.placeholder = "静态回放模式 — 用 python3 server.py --repo … 启动控制台即可真实运行任务";
    document.getElementById("approval-btn").disabled = true;
    const modelBtn = document.getElementById("model-btn");
    if (modelBtn) modelBtn.disabled = true;
    document.getElementById("send").disabled = true;
    setFoot("离线 · 只读回放", "");
    paintModelBadge();
    return;
  }
  // 通用委托是产品默认入口；金融研究作为参考负载仍可显式选择。
  const preferred = ["general-research", "full"].find(key => templates.some(t => t.key === key));
  setTemplate(preferred || templates[0].key);
  setComposerRunning(false);
  paintModelBadge();
  updateStatusline();
  fetch("/api/tools", { cache: "no-store" }).then(r => r.ok ? r.json() : null).then(data => {
    if (!data || !Array.isArray(data.tools)) return;
    toolContracts = data.tools;
    const trace = shownTrace();
    if (trace) renderRail(trace, store.check || { ok: false, reason: "" });
  }).catch(() => { /* the tools tab will show 加载中 */ });
  autosize(document.getElementById("composer-ta"));
  refreshRuns();
  setInterval(refreshRuns, 2500);
}

async function selectRun(id) {
  const ticket = viewGate.begin();
  previewRetainRun(id);
  leaveChat();
  if (intake.active) closeIntake(false);
  if (settingsOpen) closeSettingsPage(false);
  ledgerOpen = false;
  evExpanded.clear();
  if (!ticket.isCurrent()) return;
  const existing = sessions.get(id);
  if (existing) return openLive(id, existing.objective, existing.template);
  const run = runHistory.find(item => item.id === id);
  if (run && (run.status === "running" || !run.tracePath)) {
    return openLive(id, run.objective, run.template);
  }
  if (activeSession()) detachLive();
  store.key = "run:" + id;
  renderNav();
  const cached = cache.get("run:" + id);
  if (cached) {
    await renderMode("run", {
      trace: cached,
      title: tplTitle(run ? run.template : ""),
      internalView: true,
    });
    return;
  }
  renderMain(`<div class="empty">加载运行记录…</div>`, { mode: "loading" });
  const outcome = await settleLatest(ticket, () => fetch(runTraceUrl(id), { cache: "no-store" }).then(response => {
    if (!response.ok) throw new Error(`HTTP ${response.status}`);
    return response.json();
  }));
  if (outcome.stale) return;
  if (outcome.error) {
    renderMain(`<div class="empty">无法加载运行记录：${esc(outcome.error.message)}</div>`, { mode: "error" });
    return;
  }
  const trace = outcome.value;
  cache.set("run:" + id, trace);
  if (!ticket.isCurrent()) return;
  await renderMode("run", {
    trace,
    title: tplTitle(run ? run.template : ""),
    internalView: true,
  });
  if (!ticket.isCurrent()) return;
  renderNav();
}

/* ------------------------------------- LOGIC LAYER — trace 加载与视图状态 */

const TRACE_CANDIDATES = key => [
  `traces/${key}.trace.json`,
  `../work/demo/${key}.trace.json`,
  `work/demo/${key}.trace.json`,
];

async function loadTrace(key) {
  if (cache.has(key)) return cache.get(key);
  for (const url of TRACE_CANDIDATES(key)) {
    try {
      const response = await fetch(url, { cache: "no-store" });
      if (!response.ok) continue;
      const trace = await response.json();
      cache.set(key, trace);
      return trace;
    } catch { /* try next */ }
  }
  return null;
}

async function select(key, label) {
  const ticket = viewGate.begin();
  leaveChat();
  if (intake.active) closeIntake(false);
  if (settingsOpen) closeSettingsPage(false);
  if (key.startsWith("run:")) return selectRun(key.slice(4));
  previewRetainRun(null);
  ledgerOpen = false;
  evExpanded.clear();
  if (activeSession()) detachLive();
  store.key = key;
  renderNav();
  renderMain(`<div class="empty">加载 ${esc(label)}…</div>`, { mode: "loading" });
  const trace = await loadTrace(key);
  if (!ticket.isCurrent()) return;
  if (!trace) {
    document.getElementById("chain-badge").className = "chain-pill";
    document.getElementById("chain-badge").innerHTML = `<span class="dot"></span><span>无数据</span>`;
    renderMain(`<div class="empty">
      ${esc(key)} 还没有 trace。先运行 <code>python demo.py ${esc(key)}</code>，或 <code>python demo.py all</code> 一次生成全部。
    </div>`, { mode: "error" });
    return;
  }
  await renderMode("run", { trace, title: label, internalView: true });
  if (!ticket.isCurrent()) return;
  renderNav();
}

/* ----------------- LOGIC LAYER — 哈希验证 / 复制 / 导出 / 指令绑定入口 */

async function reverify() {
  const trace = shownTrace();
  if (!trace) return;
  const check = await verifyChain(trace);
  const badge = document.getElementById("chain-badge");
  badge.className = "chain-pill " + (check.ok ? "ok" : "bad") + " pulse";
  badge.innerHTML = check.ok
    ? `<span class="dot"></span><span>链验证通过 · ${check.events} events</span>`
    : `<span class="dot"></span><span>链断裂 · ${esc(check.reason)}</span>`;
  setTimeout(() => badge.classList.remove("pulse"), 700);
}

function exportTrace() {
  const trace = shownTrace();
  if (!trace) return;
  const name = (store.key ? store.key.replace(/:/g, "-") : "trace") + ".trace.json";
  const blob = new Blob([JSON.stringify(trace, null, 2)], { type: "application/json" });
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url; a.download = name; a.click();
  URL.revokeObjectURL(url);
  toast("已导出 trace JSON");
}

/* -------------------------------------- LOGIC LAYER — 运行创建 / 恢复 / 重试 */

function currentRun() {
  if (store.key && store.key.startsWith("run:")) {
    return runHistory.find(item => item.id === store.key.slice(4)) || null;
  }
  return null;
}

async function togglePin(id) {
  const run = runHistory.find(item => item.id === id);
  if (!run) return;
  run.pinned = !run.pinned;
  // 置顶会同时改变两处：主列表少一行、置顶段多一行 —— 一次重绘两处
  renderNav();
  try {
    const response = await fetch(`/api/runs/${encodeURIComponent(id)}/meta`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ pinned: run.pinned }),
    });
    if (!response.ok) throw new Error(`HTTP ${response.status}`);
    toast(run.pinned ? "已固定" : "已取消固定");
  } catch {
    run.pinned = !run.pinned;
    renderNav();
    toast("固定失败");
  }
}

function startRename(id, labelEl) {
  const run = runHistory.find(item => item.id === id);
  if (!run || !labelEl) return;
  const input = document.createElement("input");
  input.className = "rename-input";
  input.value = run.name || shortObjective(run.objective);
  input.spellcheck = false;
  labelEl.replaceWith(input);
  input.focus();
  input.select();
  let done = false;
  const commit = async save => {
    if (done) return;
    done = true;
    const value = input.value.trim();
    if (save && value && value !== (run.name || shortObjective(run.objective))) {
      try {
        const response = await fetch(`/api/runs/${encodeURIComponent(id)}/meta`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ name: value }),
        });
        if (!response.ok) throw new Error(`HTTP ${response.status}`);
        const updated = await response.json();
        run.name = updated.name || "";
        toast("已重命名");
      } catch {
        toast("重命名失败");
      }
    }
    renderRuns();
  };
  input.addEventListener("keydown", event => {
    if (event.key === "Enter") { event.preventDefault(); commit(true); }
    else if (event.key === "Escape") { event.preventDefault(); commit(false); }
  });
  input.addEventListener("blur", () => commit(false));
}

function costChipsHtml(trace) {
  const b = lastBudget(trace);
  if (!b) return "";
  const lim = b.limits || {};
  return `<div class="chips">
    <span class="mini">成本 ${num(b.cost_used_microusd)} µUSD</span>
    <span class="mini">calls ${b.calls_used}/${num(lim.max_calls || 0)}</span>
    <span class="mini">reads ${b.reads_used}/${num(lim.max_reads || 0)}</span>
    <span class="mini">tokens ${num(b.tokens_used)}</span>
  </div>${tokenSplitHtml(trace)}`;
}

function runActionsHtml(trace) {
  /* 对话流里只有恢复动作（Claude Code 式：会话是会话，治理在审计台）。
     签发报告走 /report 命令，诊断复制在运行详情页——不再是常驻卡片。 */
  const terminal = trace.terminal || {};
  const status = terminal.status || "";
  if (!status || status === "succeeded") return "";
  if (!(store.key && store.key.startsWith("run:"))) return "";
  const failure = terminal.failure || {};
  const run = currentRun();
  const session = activeSession();
  const liveId = session && session.id;
  const canResume = !run || !!run.taskId || (liveId && liveId === run.id);
  const resumable = (failure.code === "BUDGET_EXCEEDED" || failure.code === "ROUND_LIMIT")
    && !(session && session.running)
    && canResume;
  const resume = resumable ? `<button class="a-btn strong" data-act="resume">追加预算并继续</button>` : "";
  const retry = status && status !== "succeeded"
    ? `<button class="a-btn" data-act="retry">重试</button>` : "";
  if (!resume && !retry) return "";
  return `<div class="actions">${resume}${retry}</div>`;
}

/* ---------------- MIXED — 报告构建/链验证逻辑（不改）+ 浮层 DOM 操作 */

let lastReportHtml = null;
let lastReportName = "fcode-report.html";

async function openReport() {
  const initial = shownTrace();
  if (!initial || !(initial.terminal && initial.terminal.status)) {
    toast("运行结束后才能签发报告");
    return;
  }
  const run = currentRun();
  const currentRunId = (store.key || "").startsWith("run:") ? store.key.slice(4) : (run && run.id);
  const pendingReview = currentRunId ? waitForReviewTraceRefresh(currentRunId) : null;
  if (pendingReview) await pendingReview;
  const trace = shownTrace();
  const check = await verifyChain(trace);
  const latest = shownTrace();
  const task = latest.task || {};
  const title = run ? (run.name || shortObjective(run.objective)) : shortObjective(task.objective || "工作底稿");
  lastReportHtml = FCReport.build(latest, {
    title,
    runId: run ? run.id : (store.key || "trace"),
    check,
    generatedAt: new Date().toISOString().replace("T", " ").slice(0, 19) + "Z",
  });
  lastReportName = "fcode-report-" + String(run ? run.id : (store.key || "trace")).replace(/[^a-zA-Z0-9-]+/g, "-") + ".html";
  document.getElementById("report-title").textContent = title;
  document.getElementById("report-frame").srcdoc = lastReportHtml;
  document.getElementById("report-layer").hidden = false;
}

function closeReport() {
  const layer = document.getElementById("report-layer");
  if (layer) layer.hidden = true;
  const frame = document.getElementById("report-frame");
  if (frame) frame.srcdoc = "";
  lastReportHtml = null;
}

function downloadReport() {
  if (!lastReportHtml) return;
  const bridge = desktopBridge();
  if (bridge && bridge.save_report) {
    bridge.save_report(lastReportName, lastReportHtml).then(result => {
      if (result && result.saved) toast("报告已保存 · " + result.path);
      else if (result) toast("已取消保存");
    }).catch(() => toast("保存失败"));
    return;
  }
  const blob = new Blob([lastReportHtml], { type: "text/html" });
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url; a.download = lastReportName; a.click();
  URL.revokeObjectURL(url);
  toast("报告已下载 · 可离线打开与转发");
}

function printReport() {
  const frame = document.getElementById("report-frame");
  try {
    frame.contentWindow.focus();
    frame.contentWindow.print();
  } catch {
    toast("此环境不支持内嵌打印，请下载后打开打印");
  }
}

function openResumeForm() {
  const trace = shownTrace() || {};
  const budget = lastBudget(trace);
  const lim = (budget && budget.limits) || {};
  const host = document.querySelector('[data-thread-item="error"] .th-answer-actions')
    || document.querySelector('[data-thread-item="answer"] .th-answer-actions');
  if (!host) return;
  if (host.querySelector(".resume-form")) return;
  const calls = (lim.max_calls || 0) + 6;
  const reads = (lim.max_reads || 0) + 10;
  const cost = (lim.max_cost_microusd || 0) + 20000;
  const tokens = (lim.max_tokens || 0) + 60000;
  const form = document.createElement("div");
  form.className = "resume-form";
  form.innerHTML = `
    <div class="rf-title">追加预算并继续</div>
    <div class="rf-grid">
      <label>calls <input type="number" data-resume="maxCalls" min="${lim.max_calls || 0}" value="${calls}" inputmode="numeric"></label>
      <label>reads <input type="number" data-resume="maxReads" min="${lim.max_reads || 0}" value="${reads}" inputmode="numeric"></label>
      <label>µUSD <input type="number" data-resume="maxCostMicrousd" min="${lim.max_cost_microusd || 0}" value="${cost}" inputmode="numeric"></label>
      <label>tokens <input type="number" data-resume="maxTokens" min="${lim.max_tokens || 0}" value="${tokens}" inputmode="numeric"></label>
    </div>
    <div class="rf-foot">
      <span class="hint">从事件日志续跑，已读资料不重发 · 轮次上限 +6</span>
      <span class="grow"></span>
      <button class="a-btn" data-resume-cancel>取消</button>
      <button class="a-btn strong" data-resume-apply>继续运行</button>
    </div>
    <div class="rf-error" hidden></div>`;
  host.appendChild(form);
  const first = form.querySelector("input");
  if (first) first.focus();
}

async function resumeRun() {
  const form = document.querySelector(".resume-form");
  if (!form) return;
  const s = activeSession();
  const id = store.key && store.key.startsWith("run:") ? store.key.slice(4) : null;
  if (!id) { toast("没有可续跑的运行"); return; }
  const saved = runHistory.find(item => item.id === id);
  if (saved && !saved.taskId && !(s && s.id === id)) { toast("这条运行没有可续跑的持久任务"); return; }
  const read = key => Number((form.querySelector(`[data-resume="${key}"]`) || {}).value || 0);
  const payload = {
    maxCalls: read("maxCalls"),
    maxReads: read("maxReads"),
    maxCostMicrousd: read("maxCostMicrousd"),
    maxTokens: read("maxTokens"),
    extraRounds: 6,
    requestId: (globalThis.crypto?.randomUUID?.() || `resume-${Date.now()}-${Math.random().toString(16).slice(2)}`),
  };
  if (payload.maxCalls < 1 || payload.maxReads < 1 || payload.maxCostMicrousd < 1
      || payload.maxTokens < 1) {
    toast("预算上限必须是正整数");
    return;
  }
  const button = form.querySelector("[data-resume-apply]");
  if (button) button.disabled = true;
  try {
    const response = await fetch(`/api/runs/${encodeURIComponent(id)}/resume`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    if (!response.ok) {
      const error = await response.json().catch(() => ({}));
      throw new Error(error.error || `HTTP ${response.status}`);
    }
    const current = activeSession();
    const run = runHistory.find(item => item.id === id) || (current && current.id === id ? current : null);
    const trace = shownTrace();
    const objective = (run && run.objective) || (trace && trace.task && trace.task.objective) || "";
    const template = (run && run.template) || ((trace && trace.task && trace.task.binding || {}).scenario) || "full";
    toast("预算已追加 · 从事件日志续跑");
    // 续跑让同一个 run 恢复运行：丢弃旧会话缓存，重新以运行态打开
    const stale = sessions.get(id);
    const priorModel = stale
      ? (stale.confirmedModel || (stale.trace && stale.trace.model && stale.trace.model.provider) || "")
      : "";
    if (stale) { if (stale.es) stale.es.close(); sessions.delete(id); }
    if (store.sessionId === id) store.sessionId = null;
    cache.delete("run:" + id);
    openLive(id, objective, template, priorModel);
    refreshRuns({ force: true });
  } catch (error) {
    if (button) button.disabled = false;
    const line = form.querySelector(".rf-error");
    if (line) {
      line.hidden = false;
      line.textContent = error.message;
    }
  }
}

/* Operator-confirmed recovery of MODEL_OUTCOME_UNKNOWN. The button in the
   failure card has already asked a second, inline confirmation; this is the
   only place that actually POSTs, so a single click can never re-bill. */
async function recoverUnknownRun() {
  const id = store.key && store.key.startsWith("run:") ? store.key.slice(4) : null;
  if (!id) { toast("没有可恢复的运行"); return; }
  const button = document.querySelector("[data-recover-apply]");
  if (button) button.disabled = true;
  try {
    const response = await fetch(`/api/runs/${encodeURIComponent(id)}/recover`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({}),
    });
    if (!response.ok) {
      const error = await response.json().catch(() => ({}));
      throw new Error(error.error || `HTTP ${response.status}`);
    }
    const current = activeSession();
    const run = runHistory.find(item => item.id === id) || (current && current.id === id ? current : null);
    const trace = shownTrace();
    const objective = (run && run.objective) || (trace && trace.task && trace.task.objective) || "";
    const template = (run && run.template) || ((trace && trace.task && trace.task.binding || {}).scenario) || "full";
    toast("已确认恢复 · 以新一轮继续（可能重复计费）");
    const stale = sessions.get(id);
    const priorModel = stale
      ? (stale.confirmedModel || (stale.trace && stale.trace.model && stale.trace.model.provider) || "")
      : "";
    if (stale) { if (stale.es) stale.es.close(); sessions.delete(id); }
    if (store.sessionId === id) store.sessionId = null;
    cache.delete("run:" + id);
    openLive(id, objective, template, priorModel);
    refreshRuns({ force: true });
  } catch (error) {
    if (button) button.disabled = false;
    toast(error.message || "恢复失败");
  }
}

async function retryRun(objective, template) {
  try {
    const response = await fetch("/api/runs", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ objective, template, approval: approvalMode }),
    });
    if (!response.ok) throw new Error(`HTTP ${response.status}`);
    const run = await response.json();
    toast("已重新提交");
    openLive(run.id, objective, run.template, modelChoice.key);
    refreshRuns({ force: true });
  } catch (error) {
    toast("重试失败：" + error.message);
  }
}

function retryCurrent() {
  const run = currentRun();
  const trace = shownTrace() || {};
  const task = trace.task || {};
  const s = activeSession();
  const objective = (run && run.objective) || task.objective || (s && s.objective);
  const template = (run && run.template) || (task.binding || {}).scenario || (s && s.template);
  if (objective && template) retryRun(objective, template);
  else toast("没有可重试的运行");
}

async function copyText(text) {
  try {
    await navigator.clipboard.writeText(text);
    return true;
  } catch { /* fall through to execCommand */ }
  try {
    const area = document.createElement("textarea");
    area.value = text;
    area.style.position = "fixed";
    area.style.opacity = "0";
    document.body.appendChild(area);
    area.select();
    const ok = document.execCommand("copy");
    area.remove();
    return ok;
  } catch {
    return false;
  }
}

async function copyDiagnostics() {
  const run = currentRun();
  const trace = shownTrace() || {};
  const terminal = trace.terminal || {};
  const failure = terminal.failure || {};
  const task = trace.task || {};
  const s = activeSession();
  const active = s && s.running ? s : null;
  const check = store.check;
  const lines = [
    "FCode · 运行诊断",
    `run: ${(run && run.id) || (active && active.id) || store.key || "（未选择运行）"}`,
    `template: ${(run && run.template) || (task.binding || {}).scenario || (active && active.template) || "—"}`,
    `objective: ${task.objective || (run && run.objective) || (active && active.objective) || "—"}`,
    `status: ${terminal.status || (run && run.status) || (active ? "running" : "—")}` +
      (failure.code ? ` · ${failure.code}` : "") + (failure.message ? ` · ${failure.message}` : ""),
    `rounds/events: ${(trace.rounds || []).length}/${(trace.events || []).length}` +
      (check ? ` · chain: ${check.ok ? "ok" : "broken(" + check.reason + ")"}` : ""),
    run && run.error ? `error: ${run.error}` : "",
    `at: ${new Date().toISOString()}`,
  ].filter(Boolean);
  const ok = await copyText(lines.join("\n"));
  toast(ok ? "诊断信息已复制" : "复制失败");
}

/* ------------------------------------------------ LOGIC LAYER — 通知授权 */

const NOTIFY_KEY = "fa.notify";
let notifyOn = localStorage.getItem(NOTIFY_KEY) === "1";

function notifyReady() {
  return notifyOn && ("Notification" in window) && Notification.permission === "granted";
}

async function toggleNotify() {
  if (notifyOn) {
    notifyOn = false;
    localStorage.setItem(NOTIFY_KEY, "0");
    syncSettings();
    toast("完成通知已关闭");
    return;
  }
  if (!("Notification" in window)) {
    syncSettings();
    toast("此浏览器不支持系统通知");
    return;
  }
  const permission = Notification.permission === "granted"
    ? "granted"
    : await Notification.requestPermission();
  if (permission !== "granted") {
    syncSettings();
    toast("通知权限未授予");
    return;
  }
  notifyOn = true;
  localStorage.setItem(NOTIFY_KEY, "1");
  syncSettings();
  toast("完成通知已开启");
}

let settingsOpen = false;   // 多个 surface 读写（quickStart/openLedger/chat-ui/键盘），归本文件

/* 设置页（app/settings.js，拆分切片 4b）。偏好变量本体仍在本文件
   （被多个 surface 读写），经 getter/setter 注入;chat-config 的解构
   在本接线点之后,用箭头延迟读取。 */
const {
  applyMotion, syncSettings, openSettingsPage, closeSettingsPage,
  toggleSettingsPage, bindSettings, notify, activateSettingsSection,
} = createSettings({
  APPROVAL_MODES, MOTION_KEY, NOTIFY_KEY, store,
  getMotionOn: () => motionOn,
  setMotionOn: v => { motionOn = v; },
  getNotifyOn: () => notifyOn,
  setNotifyOn: v => { notifyOn = v; },
  getRailFilter: () => railFilter,
  setRailFilter: v => { railFilter = v; },
  getApprovalMode: () => approvalMode,
  setApprovalMode,
  getToolContracts: () => toolContracts,
  setToolContracts: v => { toolContracts = v; },
  getRunHistory: () => runHistory,
  getHealth: () => health,
  getSettingsOpen: () => settingsOpen,
  setSettingsOpen: v => { settingsOpen = v; },
  intake, closeIntake: (...a) => closeIntake(...a),
  leaveChat: (...a) => leaveChat(...a),
  renderMode, toast, shownTrace, renderRail,
  copyDiagnostics, reverify, toggleNotify,
  refreshChatMemory: (...a) => refreshChatMemory(...a),
  deleteChatMemory: (...a) => deleteChatMemory(...a),
  desktopBridge, notifyReady,
  syncChatConfig: (...a) => syncChatConfig(...a),
  saveChatConfig: (...a) => saveChatConfig(...a),
  clearChatConfigKey: (...a) => clearChatConfigKey(...a),
  setDefaultChatModel: (...a) => setDefaultChatModel(...a),
  addChatConfigProvider: (...a) => addChatConfigProvider(...a),
  setAddChatKind: (...a) => setAddChatKind(...a),
  applyChatPreset: (...a) => applyChatPreset(...a),
  setCardChatKind: (...a) => setCardChatKind(...a),
  deleteChatConfigProvider: (...a) => deleteChatConfigProvider(...a),
  testChatConfig: (...a) => testChatConfig(...a),
  deleteVisionConfig: (...a) => deleteVisionConfig(...a),
  selectChatConfigProvider: (...a) => selectChatConfigProvider(...a),
  openAddChatConfig: (...a) => openAddChatConfig(...a),
  closeAddChatConfig: (...a) => closeAddChatConfig(...a),
  refreshChatConfig: (...a) => refreshChatConfig(...a),
  clearPromptHistory: () => { promptHistory.length = 0; historyIndex = -1; },
  fetchImpl: (...args) => fetch(...args),
});

/* --------------------------------------------------- RENDER LAYER — toast */

let toastTimer = null;
function toast(message) {
  const el = document.getElementById("toast");
  if (!el) return;
  el.textContent = message;
  el.hidden = false;
  requestAnimationFrame(() => el.classList.add("on"));
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => {
    el.classList.remove("on");
    setTimeout(() => { if (!el.classList.contains("on")) el.hidden = true; }, 220);
  }, 1700);
}

/* ⌘K 命令面板（app/command-palette.js，拆分切片 4d）。
   动作清单按语境组装与键盘游标都在模块里;slash 菜单与输入历史
   与 composer 键盘状态机共享游标,仍在本文件。 */
const {
  setAllRounds, focusComposer, renderPalette, openPalette, closePalette,
  togglePalette, runPaletteItem, activeIndex, setActiveIndex, paletteNav,
  resetPaletteActive,
} = createCommandPalette({
  activeSession, currentRun, stopRun, retryCurrent, copyDiagnostics, exportTrace,
  openReport, reverify, replay, selectRun, startIntake, toggleNotify,
  shownTrace, store, toast, runLabel,
  getNotifyOn: () => notifyOn,
  getRunHistory: () => runHistory,
  fillGovComposer, newGovDialog, showGovSurface,
});

/* -------------------- MIXED — 命令匹配/执行（不改）+ 菜单渲染 */
/* Codex 式入口：输入框以 / 开头弹出命令面板，↑↓ 选择，Tab 补全，Enter 执行。 */
const SLASH_COMMANDS = [
  { cmd: "/new", desc: "新对话", run: () => newChat() },
  { cmd: "/账本", desc: "对话内打开工作区账本卡", run: () => pushWorkspaceCard("ledger") },
  { cmd: "/状态", desc: "对话内查看进行中的运行", run: () => pushWorkspaceCard("status") },
  { cmd: "/定时", desc: "对话内查看定时任务", run: () => pushWorkspaceCard("scheduled") },
  { cmd: "/挖洞", desc: "治理台:对目标发起 REA 挖洞（/挖洞 <target> [--target-md <path>] [--osv-snapshot <json>]）", run: arg => startGovAudit(arg) },
  { cmd: "/audit", desc: "治理台:对目标发起 REA 挖洞（/audit <target>）", run: arg => startGovAudit(arg) },
  { cmd: "/判断", desc: "治理台:操作员判断与审计处置汇总卡", run: () => showGovJudgments() },
  { cmd: "/链", desc: "治理台:验证一次审计的签名链（/链 <audit_id>）", run: arg => showGovChain(arg) },
  { cmd: "/ledger", desc: "打开工作台账本", run: () => pushWorkspaceCard("ledger") },
  { cmd: "/report", desc: "签发当前运行的审计报告", run: () => openReport() },
  { cmd: "/stop", desc: "在轮次边界停止当前运行", run: () => stopRun() },
  { cmd: "/allow", desc: "批准挂起的审批请求", run: () => decideApproval(true) },
  { cmd: "/deny", desc: "拒绝挂起的审批请求", run: () => decideApproval(false) },
  { cmd: "/remember", desc: "把一句话存进长期记忆（如：/remember 口径基准是 CNY）", run: arg => rememberChatMemory(arg) },
  { cmd: "/help", desc: "快捷键与命令说明", run: () => toast("⌘K 面板 · ⌘N 新建对话 · ⌘, 设置 · ⌘. 停止 · ⌘↵ 允许 · ⌘⌫ 拒绝 · ↑↓ 历史") },
  { cmd: "/clear", desc: "清空输入框", run: () => { const ta = document.getElementById("composer-ta"); ta.value = ""; autosize(ta); } },
];
let slashIndex = 0;
let slashItems = [];
const promptHistory = (() => {
  try { return JSON.parse(localStorage.getItem("fa.history") || "[]"); } catch { return []; }
})();
let historyIndex = -1;
let draftBeforeHistory = "";

function slashMenuEl() {
  let el = document.getElementById("slash-menu");
  if (!el) {
    el = document.createElement("div");
    el.id = "slash-menu";
    el.className = "slash-menu";
    el.hidden = true;
    document.getElementById("composer-box").appendChild(el);
    el.addEventListener("mousedown", event => {
      const item = event.target.closest("[data-slash]");
      if (item) { event.preventDefault(); runSlash(item.dataset.slash); }
    });
  }
  return el;
}

function updateSlashMenu() {
  const ta = document.getElementById("composer-ta");
  const menu = slashMenuEl();
  const value = ta.value;
  if (!value.startsWith("/")) { menu.hidden = true; slashItems = []; return; }
  // 只按命令词匹配（输入 /remember 一句话 时菜单保持开启）——
  // 此前用整段输入匹配，参数一打菜单就关，Enter 会把命令当普通消息发出
  const word = value.slice(1).trim().toLowerCase().split(/\s+/)[0] || "";
  // 治理视图只列治理命令(零模型控制台:委托/记忆类命令在这里没有语义)
  const govView = ["gov", "audit"].includes(document.getElementById("main")?.dataset.view);
  slashItems = filterSlashCommands(SLASH_COMMANDS, { gov: govView }).filter(c =>
    c.cmd.slice(1).startsWith(word) || c.desc.toLowerCase().includes(word));
  if (!slashItems.length) { menu.hidden = true; return; }
  slashIndex = Math.min(slashIndex, slashItems.length - 1);
  menu.innerHTML = slashItems.map((c, i) => `<div class="slash-item${i === slashIndex ? " active" : ""}" data-slash="${esc(c.cmd.slice(1))}">
    <span class="cmd">${esc(c.cmd)}</span><span class="desc">${esc(c.desc)}</span></div>`).join("");
  menu.hidden = false;
}

function runSlash(name) {
  const command = SLASH_COMMANDS.find(c => c.cmd === "/" + name);
  const ta = document.getElementById("composer-ta");
  // 带参命令（如 /remember 一句话）：命令词后面的剩余文本作为参数
  const rest = command ? ta.value.slice(command.cmd.length).trim() : "";
  ta.value = "";
  autosize(ta);
  slashMenuEl().hidden = true;
  slashItems = [];
  if (command) command.run(rest);
}

function pushHistory(text) {
  if (!text) return;
  promptHistory.push(text);
  while (promptHistory.length > 50) promptHistory.shift();
  try { localStorage.setItem("fa.history", JSON.stringify(promptHistory)); } catch { /* quota */ }
  historyIndex = -1;
}

/* W1 工作区命令卡：把账本/状态/定时渲染成对话内的本地卡片（role:"wcard"，
   不 POST、不进模型上下文）。没有打开的线程时回落到对应页面——
   卡片是对话功能的入口，不是替代页面路由。 */
async function pushWorkspaceCard(kind) {
  if (!chat.current) {
    renderMode(kind === "scheduled" ? "scheduled" : "ledger");
    return;
  }
  try {
    let cardHtml = "";
    if (kind === "ledger") {
      cardHtml = ledgerCardHtml(runHistory, { tplTitle });
    } else if (kind === "status") {
      cardHtml = statusCardHtml(runHistory);
    } else if (kind === "scheduled") {
      const r = await fetch("/api/schedules", { cache: "no-store" });
      const data = r.ok ? await r.json() : { schedules: [] };
      cardHtml = scheduledCardHtml(data.schedules || []);
    }
    if (!cardHtml) return;
    chat.current.messages.push({ id: "wcard-" + Date.now(), role: "wcard", cardHtml });
    renderChat({ forceBottom: true });
  } catch (error) {
    toast("命令卡生成失败：" + error.message);
  }
}

/* ================================================================ 治理台（G1）
   治理区有两个面：
   - 对话（默认）：操作员命令 + 控制台响应卡，像 Work 一样可以打字；
   - 审计台：目标聚合 → 发现表 → 证据详情，Phase1 的审计复核面。

   数据 = 服务端事实（bundle 落盘持久 / 手动与团队运行都写 bot_runs），
   动作 = 确定性操作（POST /api/gov/runs 等）。模型不进环——审计证据的
   公信力押在 "no model in the loop" 上。 */

const govJobs = new Map(); // run_id → {run_id, target, status, audit_id, findings, evidence, error}
const govRecent = { runs: [], loaded: false, error: false, seq: 0 }; // 治理台空态的最近运行
const govFindings = new Map(); // audit_dir → {findings, target, profile}（处置/修复闭环投影）
let govPollTimer = null;
let govBundle = null;
let govSurface = "dialog"; // dialog | team | bot | evolution（审计台是独立 view=audit）
const govDialog = []; // {kind:"user"|"job"|"card"|"msg", text/jobId/html/id}
/* 治理对话线程：与服务端 /api/gov/chat/* 一一对应。模型可对话与提案，
   发起审计仍要操作员点确认（宿主侧 confirm），前端没有任何自发执行路径。 */
const govChat = {
  thread: { id: null, title: "", messages: [] },
  streaming: false,
  controller: null,
  dismissed: new Set(),
  busy: new Set(),
  paintTimer: null,
  paintMessage: null,
  paneOpen: false,
};
const govWork = {
  dir: "", severity: "all", unhandled: false, query: "", finding: "", inspector: "",
  // 从调查分栏跳进独立审计视图时，要把当时选中的发现一起带过去
  // （loadGovAuditBundle 会清空 finding）。
  pendingFinding: "",
};
let govTargets = [];
let govTargetQuery = "";
let govTargetsState = "loading";
const govAudit = {
  dir: "", bundle: null, records: [], chain: null, seq: 0, loading: false,
  acceptance: null, error: "",
};
const govTeam = {
  bots: [], runs: [], explanations: {}, swarms: [], plans: [], loaded: false, stale: false,
  planBusy: "",
};
let govTeamSeq = 0;
let govTeamTimer = null;
let govTeamSig = "";
let govBotSelected = "auditor";
let govRoutineSelected = "auditor";
let govBotDetailId = "";
let govBotDetailTimer = null;
let govBotDetailSeq = 0;
let govBotDetailSig = "";
const govBotDetail = { bot: null, runs: [], loaded: false };

function govActive() {
  const view = document.getElementById("main")?.dataset.view;
  return view === "gov" || view === "audit";
}

/* 治理台是命令控制台，不冒充聊天：操作员命令用提示符回显，响应以
   FCode 终端标记开头。作业状态、结果与操作仍由原有事实卡负责。 */
function govUserEntryHtml(text) {
  return `<div class="gov-entry user"><span class="gov-command-prompt" aria-hidden="true">›</span><span class="gov-echo">${esc(text)}</span></div>`;
}

function govConsoleEntryHtml(html) {
  if (!html) return "";
  return `<div class="gov-entry console"><span class="gov-console-mark" aria-hidden="true"><svg viewBox="0 0 24 24"><path d="M5 5h14v14H5z"/><path d="M8 9l3 3-3 3M13 15h3"/></svg></span><div class="gov-entry-body">${html}</div></div>`;
}

function govRunTargetLabel(target) {
  const value = String(target || "").replace(/[\\/]+$/, "");
  return value.split(/[\\/]/).filter(Boolean).pop() || value || "目标";
}

function govRecentRunsHtml() {
  if (!govRecent.loaded) return '<div class="gov-recent" role="status">正在读取最近运行…</div>';
  if (govRecent.error) return '<div class="gov-recent" role="status">最近运行暂不可用，请稍后重新打开治理台。</div>';
  if (!govRecent.runs.length) {
    return `<div class="gov-recent">
      <div class="gov-recent-head"><span>最近运行</span></div>
      <div class="gov-recent-empty">还没有运行；直接描述目标，例如“帮我审计 https://…”即可。</div>
    </div>`;
  }
  const rows = govRecent.runs.slice(0, 3).map(run => {
    const state = run.status === "done" ? "完成"
      : run.status === "failed" ? "失败"
      : run.status === "pending" ? "待批准" : "执行中";
    const source = run.source === "console" ? "对话"
      : run.source === "swarm" ? "蜂群"
      : run.trigger === "routine" ? "定时" : "团队";
    const when = String(run.finished_at || run.started_at || "").replace("T", " ").slice(11, 16);
    const target = govRunTargetLabel(run.target);
    const label = run.bot_id === "verifier" ? `验证 ${target}` : target;
    return `<button class="gov-recent-row" type="button" data-gov-run-focus="${esc(run.run_id)}">
      <span class="gov-run-source">${esc(source)}</span>
      <b>${esc(label)}</b>
      <span class="gov-recent-state is-${esc(run.status || "")}">${esc(state)}</span>
      <span class="gov-recent-meta">${num(run.findings || 0)} 发现${when ? " · " + esc(when) : ""}</span>
    </button>`;
  }).join("");
  return `<div class="gov-recent">
    <div class="gov-recent-head"><span>最近运行</span>
      <button class="gov-wb-button quiet" type="button" data-gov-channel>查看全部 →</button></div>
    <div class="gov-recent-list">${rows}</div>
  </div>`;
}

let caseRequest = 0;
async function openWorkCase(button) {
  if (govChat.streaming || govChat.busy.size) return toast("当前治理请求结束后再切换案例");
  const runId = button.dataset.caseOpen;
  const recheck = button.hasAttribute("data-recheck");
  const ticket = ++caseRequest;
  const epoch = viewGate.sequence, dialog = govDialogEpoch;
  const current = () => ticket === caseRequest && epoch === viewGate.sequence && dialog === govDialogEpoch;
  const label = button.textContent;
  button.disabled = true;
  button.textContent = "核验中…";
  try {
    const item = await readGovJson("/api/gov/cases", {
      method:"POST", headers:{"Content-Type":"application/json"}, body:JSON.stringify({runId, recheck})
    });
    if (item.id !== runId || !item.thread) throw new Error("案例与运行不匹配");
    if (!current()) return;
    if (recheck && govChat.thread.id === item.thread) {
      govChat.workCase = item;
      paintGovDialog();
      return;
    }
    const thread = await readGovJson("/api/gov/chat/threads/" + encodeURIComponent(item.thread));
    if (!current() || govChat.streaming || govChat.busy.size) return;
    if (thread.id !== item.thread || !Array.isArray(thread.messages)) throw new Error("案例对话不匹配");
    govDialogEpoch++;
    cancelGovChatPaint();
    closeGovPicker();
    closeGovAuditPane();
    govChat.dismissed.clear();
    govChat.workCase = item;
    govChat.thread = thread;
    govDialog.length = 0;
    thread.messages.forEach((_,index) => govDialog.push({kind:"msg", index}));
    showGovSurface("dialog");
    paintGovDialog();
    const input = document.getElementById("composer-ta");
    if (input) { input.value = ""; autosize(input); paintGovInput(); }
    document.querySelector(".gov-case")?.scrollIntoView({block:"start"});
  } catch (error) {
    if (current()) toast("无法打开复核记录 · " + error.message);
  } finally {
    button.disabled = false;
    button.textContent = label;
  }
}

function govDialogIntroHtml() {
  return governanceHomeHtml({ crew: govHomeCrewHtml(), recent: govRecentRunsHtml() });
}

function paintGovDialog(scroll = false) {
  const host = document.getElementById("gov-dialog-stream");
  if (!host) return;
  const rows = govDialog.map(entry => {
    if (entry.kind === "user") return govUserEntryHtml(entry.text || "");
    if (entry.kind === "msg") {
      // 条目按下标引用消息：服务端 start 事件会改写消息 id（下标稳定）。
      const message = govChat.thread.messages[entry.index];
      if (!message) return "";
      return govChatEntryHtml(message, {
        dismissed: govChat.dismissed.has(message.id),
        busy: govChat.busy.has(message.id),
      });
    }
    if (entry.kind === "job") {
      const job = govJobs.get(entry.jobId);
      return job ? govConsoleEntryHtml(govJobCardHtml(job)) : "";
    }
    return govConsoleEntryHtml(entry.html || "");
  }).join("");
  const card = govChat.workCase ? caseHtml(govChat.workCase) : "";
  const home = !rows && !card;
  host.closest(".gov-dlg")?.classList.toggle("is-home", home);
  /* 首页外壳（标识 + composer 停靠槽）只在 首页 ↔ 对话 切换时重绘：
     composer 是单实例节点，重绘前必须先搬回 footer，否则会连同事件绑定一起销毁。 */
  const shell = document.getElementById("gov-home-shell");
  if (shell && shell._govHome !== home) {
    const wrap = document.querySelector(".composer-wrap");
    const live = shell.querySelector(".composer");
    if (live && wrap) wrap.appendChild(live);
    shell.innerHTML = home ? governanceHomeShellHtml(aiAvatarHtml("idle", 84)) : "";
    shell._govHome = home;
    if (home) hydrateDoodles(shell);
  }
  const html=(card + rows) || govDialogIntroHtml();
  if(host._govLastHtml!==html){
    const restore = captureDisclosures(host);
    host.innerHTML=html;host._govLastHtml=html;
    restore(host);
    hydrateDoodles(host);
  }
  setGovStageMode(home);
  if (scroll) {
    const scroller = document.querySelector(".main");
    if (scroller) scroller.scrollTop = scroller.scrollHeight;
  }
}

function pushGovDialog(entry, scroll = false) {
  govDialog.push(entry);
  if (govDialog.length > 60) govDialog.splice(0, govDialog.length - 60);
  if (govActive() && govSurface === "dialog") paintGovDialog(scroll);
}

/* Reserve a response slot beside its command. Late results cannot move
   into another command or a newly opened conversation. */
function beginGovResponse(text, hint) {
  const slot={kind:"card",html:'<div class="gov-response-pending" role="status"><span class="gov-pending-dot"></span>'+esc(hint)+'</div>'};
  pushGovDialog({kind:"user",text},true);
  pushGovDialog(slot,true);
  return slot;
}
function finishGovResponse(slot, entry) {
  if(!slot || !govDialog.includes(slot))return;
  Object.assign(slot,entry);
  if(govComposerActive())paintGovDialog();
}

/* 治理台空态的最近运行：与频道共用 /api/gov/runs，不另建数据源。 */
async function loadGovRecent() {
  const seq = ++govRecent.seq;
  try {
    const r = await fetch("/api/gov/runs?limit=6", { cache: "no-store" });
    if (!r.ok) throw new Error("recent runs unavailable");
    const data = await r.json();
    if (!Array.isArray(data.runs)) throw new Error("invalid recent runs");
    if (seq !== govRecent.seq) return;
    govRecent.error = false;
    govRecent.runs = data.runs;
  } catch {
    if (seq !== govRecent.seq) return;
    govRecent.runs = [];
    govRecent.error = true;
  }
  govRecent.loaded = true;
  if (govActive() && govSurface === "dialog" && !govDialog.length) paintGovDialog();
}

/* 治理区的新对话（gov 区的主行动，Kimi 式分区按钮）：对话流是本机
   命令会话，清空不进链；运行、审计记录与排程是服务端事实，不受影响。
   从团队/审计台面点击时先切回对话面——「新对话」是对话面的唯一侧栏入口。 */
function newGovDialog() {
  govDialogEpoch += 1;
  govInput.historyIndex=-1;
  closeGovPicker();
  cancelGovChatPaint();
  // 新会话不继承上一条流：先中止在途回答，避免旧流收尾时改写新线程状态。
  if (govChat.controller) { try { govChat.controller.abort(); } catch { /* 已结束 */ } }
  govDialog.length = 0;
  govChat.workCase = null;
  govChat.thread = { id: null, title: "", messages: [] };
  govChat.dismissed.clear();
  govChat.busy.clear();
  closeGovAuditPane();
  const reRendered = showGovSurface("dialog");
  if (!reRendered) paintGovDialog();
  loadGovRecent();
  const ta = document.getElementById("composer-ta");
  if (ta) { ta.value = ""; autosize(ta); paintGovInput(); ta.focus(); }
  toast("治理台已开新会话");
}

/* ── 治理对话（模型可对话与提案；发起审计仍需操作员确认） ──────────────
   POST /api/gov/chat/send 走 SSE，事件复用 core/chat-streams.js 的
   applyChatEvent（start / reasoning / delta / tool_call / tool_result /
   done），所以流式思考、输出与工具卡与 Chat 区是同一套渲染与同一套头像。 */
function cancelGovChatPaint() {
  if (govChat.paintTimer) clearTimeout(govChat.paintTimer);
  govChat.paintTimer = null;
  govChat.paintMessage = null;
}

function paintGovStreamingAssistant(assistant) {
  if (!assistant || !govActive() || govSurface !== "dialog") return;
  const host = document.getElementById("gov-dialog-stream");
  const node = host ? [...host.querySelectorAll(".chat-msg[data-msg-id]")]
    .find(el => el.dataset.msgId === String(assistant.id)) : null;
  const stick = nearMainBottom();
  if (!node || !patchChatLiveMessage(node, assistant, renderMarkdown)) {
    paintGovDialog(stick);
    return;
  }
  if (stick) scrollMainBottom();
}

function scheduleGovChatPaint(assistant) {
  govChat.paintMessage = assistant;
  if (govChat.paintTimer) return;
  govChat.paintTimer = setTimeout(() => {
    govChat.paintTimer = null;
    const message = govChat.paintMessage;
    govChat.paintMessage = null;
    if (message && govChat.thread.messages.includes(message)) paintGovStreamingAssistant(message);
  }, 32);
}

function govChatMessage(id) {
  return govChat.thread.messages.find(item => item.id === id) || null;
}

async function sendGovChat(text) {
  if (govChat.streaming) { toast("治理对话正在回答，稍等片刻"); return; }
  if (!health || !health.live) { toast("回放模式：启动 server.py 后才能对话"); return; }
  ++caseRequest;
  const thread = govChat.thread;
  const model = chatModelChoice.key || "mock";
  const userMessage = { id: `pending-user-${Date.now()}`, role: "user", text, status: "ok" };
  const assistant = {
    id: `pending-assistant-${Date.now()}`, role: "assistant",
    text: "", reasoning: "", status: "streaming", usage: {}, error: {},
  };
  thread.messages.push(userMessage, assistant);
  pushGovDialog({ kind: "msg", index: thread.messages.length - 2 });
  pushGovDialog({ kind: "msg", index: thread.messages.length - 1 }, true);
  govChat.streaming = true;
  paintGovChrome(true);
  const controller = new AbortController();
  govChat.controller = controller;
  try {
    const response = await fetch("/api/gov/chat/send", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ text, threadId: thread.id || null, model }),
      signal: controller.signal,
    });
    if (!response.ok) {
      const data = await response.json().catch(() => ({}));
      throw new Error(data.error || `HTTP ${response.status}`);
    }
    if (!response.body) throw new Error("浏览器没有拿到流式响应");
    const reader = response.body.getReader();
    const decoder = new TextDecoder();
    let buffer = "";
    for (;;) {
      const { done, value } = await reader.read();
      if (done) break;
      buffer += decoder.decode(value, { stream: true });
      let boundary;
      while ((boundary = buffer.indexOf("\n\n")) >= 0) {
        const frame = buffer.slice(0, boundary);
        buffer = buffer.slice(boundary + 2);
        const event = parseSseFrame(frame);
        if (!event) continue;
        const result = applyChatEvent(thread, assistant, event);
        if (result.render) {
          cancelGovChatPaint();
          if (govActive() && govSurface === "dialog") paintGovDialog(nearMainBottom());
        } else if (result.paint || result.head) scheduleGovChatPaint(assistant);
      }
    }
  } catch (error) {
    if (error.name === "AbortError") {
      assistant.status = "cancelled";
    } else {
      assistant.status = "error";
      assistant.error = { code: "CHAT_FAILED", message: error.message };
      toast("治理对话失败：" + error.message);
    }
  } finally {
    if (assistant.status === "streaming") {
      assistant.status = "error";
      assistant.error = { code: "CHAT_STREAM_ENDED", message: "连接在回答完成前结束" };
    }
    govChat.streaming = false;
    govChat.controller = null;
    // 回读线程：提案 action 与已挂的 run 只存在于服务端消息上。
    if (thread.id && assistant.status === "ok") {
      try {
        const response = await fetch(`/api/gov/chat/threads/${encodeURIComponent(thread.id)}`, { cache: "no-store" });
        if (response.ok) {
          const server = await response.json();
          const serverMessage = (server.messages || []).find(item => item.id === assistant.id);
          if (serverMessage) {
            if (serverMessage.action) assistant.action = serverMessage.action;
            if (serverMessage.run) assistant.run = serverMessage.run;
            if (serverMessage.usage) assistant.usage = serverMessage.usage;
          }
        }
      } catch { /* 回读失败不影响已经流式渲染出来的回答 */ }
    }
    cancelGovChatPaint();
    if (govActive() && govSurface === "dialog") paintGovDialog(nearMainBottom());
    paintGovChrome(true);
  }
}

function stopGovChat() {
  if (!govChat.streaming || !govChat.controller) return;
  try { govChat.controller.abort(); } catch { /* 已结束 */ }
}

/* 提案确认：只有这里能发起审计。POST …/confirm 由宿主侧起 run，
   前端不持有任何绕过确认的执行路径。 */
async function confirmGovProposal(messageId) {
  const thread = govChat.thread;
  if (!thread.id || govChat.busy.has(messageId)) return;
  const message = govChatMessage(messageId);
  if (!message || message.run) return;
  govChat.busy.add(messageId);
  paintGovDialog();
  try {
    const response = await fetch(`/api/gov/chat/threads/${encodeURIComponent(thread.id)}/confirm`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ messageId }),
    });
    const data = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(data.error || `HTTP ${response.status}`);
    const run = data.run || {};
    const runId = String(run.run_id || "");
    message.run = run;
    if (runId) {
      govJobs.set(runId, {
        ...run, run_id: runId, source: run.source || "chat",
        target: run.target || "", status: run.status || "queued",
      });
      pushGovDialog({ kind: "job", jobId: runId }, true);
      scheduleGovPoll();
      refreshGovHistory();
    }
    toast("审计已发起 · 团队频道同步这条运行");
  } catch (error) {
    toast("发起审计失败：" + error.message);
  } finally {
    govChat.busy.delete(messageId);
    paintGovDialog();
  }
}

function dismissGovProposal(messageId) {
  govChat.dismissed.add(messageId);
  paintGovDialog();
}

/* ── 缺陷调查分栏（审计台不再是侧栏的一个面） ──────────────────────────
   宽屏（≥1260px）与对话并排，窄屏整栏切换；内容复用审计台的纯渲染器，
   独立 view=audit 仍留给深链。 */
function govAuditPaneHtml() {
  return `<aside class="gov-audit-pane" id="gov-audit-pane" aria-label="缺陷调查" hidden>
    <header class="gov-pane-head">
      <div class="gov-pane-title"><p class="eyebrow">AUDIT</p><h2>缺陷调查</h2></div>
      <div class="gov-pane-actions">
        <button class="gov-wb-button quiet" type="button" data-gov-judgments-dialog>判断汇总</button>
        <button class="gov-pane-close" type="button" data-gov-pane-close aria-label="关闭调查面板">×</button>
      </div>
    </header>
    <div class="gov-pane-body" id="gov-pane-body"></div>
  </aside>`;
}

function paintGovAuditPane() {
  const host = document.getElementById("gov-audit-pane");
  if (!host || host.hidden) return;
  const body = document.getElementById("gov-pane-body");
  if (!body) return;
  if (govAudit.loading) {
    body.innerHTML = '<div class="gov-empty-state" role="status"><b>正在读取调查记录…</b><span>等待当前目标的审计包与证据。</span></div>';
    return;
  }
  if (govAudit.error || !govBundle || govAudit.dir !== govWork.dir) {
    body.innerHTML = '<div class="gov-empty-state" role="status"><b>调查记录读取失败</b><span>未确认记录，不表示目标没有缺陷。</span></div>';
    return;
  }
  const findings = Array.isArray(govBundle.findings) ? govBundle.findings : [];
  const selected = findings.find(item => item.finding_id === govWork.finding) || null;
  const visible = filterFindings(findings, govWork);
  body.innerHTML = govSummaryHtml({ dir: govWork.dir, bundle: govBundle, findings })
    + `<div class="gov-pane-list-head"><h3>已登记发现</h3><span>${num(visible.length)} / ${num(findings.length)}</span></div>`
    + findingsTableHtml(govWork.dir, findings, govWork, govWork.finding)
    + (selected
      ? findingDetailHtml(govWork.dir, selected, { repairable: (govBundle.target || {}).profile !== "artifact" })
      : '<p class="gov-pane-hint">选择一条发现查看证据与处置。</p>');
}

async function openGovAuditPane(dir) {
  if (!dir) return;
  if (!govActive() || govSurface !== "dialog") showGovSurface("dialog");
  govChat.paneOpen = true;
  const host = document.getElementById("gov-audit-pane");
  if (host) host.hidden = false;
  document.querySelector(".gov-dlg")?.classList.add("has-pane");
  document.querySelector(".app")?.classList.add("gov-pane-mode");
  paintGovAuditPane();
  const epoch = viewGate.sequence;
  try {
    await loadGovAuditBundle(dir, epoch, { hash: false });
  } catch { /* 失败态由 paintGovAuditPane 呈现 */ }
  paintGovAuditPane();
}

function closeGovAuditPane() {
  govChat.paneOpen = false;
  const host = document.getElementById("gov-audit-pane");
  if (host) host.hidden = true;
  document.querySelector(".gov-dlg")?.classList.remove("has-pane");
  document.querySelector(".app")?.classList.remove("gov-pane-mode");
}

function govDialogErrorHtml(message) {
  return `<div class="gov-dialog-error">${esc(message)}</div>`;
}

/* 切面；需要时重绘到对应 DOM。返回是否触发了重绘。
   审计台是独立 view：旧 workbench 入口统一落到合并后的 audit 面。 */
function showGovSurface(surface) {
  if (surface === "workbench" || surface === "audit") {
    govWork.inspector = "";
    if (store.mode !== "audit" || !document.getElementById("gov-audit-targets")) {
      renderMode("audit");
      return true;
    }
    return false;
  }
  if (!["dialog", "team", "bot", "evolution"].includes(surface)) surface = "dialog";
  const changed = govSurface !== surface;
  govSurface = surface;
  // 切换器已收进侧栏：同面内不重渲染时也要点亮新面。
  paintGovSurfaceNav?.();
  const host = surface === "dialog" ? "gov-dialog-stream"
    : surface === "team" ? "gov-team-roster"
    : surface === "bot" ? "gov-bot-detail-host"
    : surface === "evolution" ? "evo-body"
    : "gov-summary";
  if (!govActive() || changed || !document.getElementById(host)) {
    renderMode("gov");
    return true;
  }
  return false;
}

function applyGovBundle(dir, bundle) {
  govBundle = bundle || null;
  if (!bundle) return;
  govFindings.set(dir, {
    findings: Array.isArray(bundle.findings) ? bundle.findings : [],
    target: (bundle.target || {}).identity || "",
    profile: (bundle.target || {}).profile || "",
  });
}

async function fetchGovBundle(dir) {
  const r = await fetch("/api/audit/bundle/" + encodeURIComponent(dir), { cache: "no-store" });
  const bundle = r.ok ? await r.json() : null;
  if (!bundle || bundle.error) throw new Error((bundle && bundle.error) || `HTTP ${r.status}`);
  return bundle;
}

/* 主区重绘入口：summary + 发现表 + 详情抽屉各自一个宿主。
   搜索框在 input 时只重绘结果列表（paintGovFindingsResults），
   避免整块 innerHTML 把焦点/光标打掉。 */
function govSetHtml(host, html) {
  if(!host || host._govLastHtml===html)return;
  host.innerHTML=html;host._govLastHtml=html;
}
function paintGovWorkbench() {
  if (!govActive()) return;
  const summaryHost=document.getElementById("gov-summary");
  if(!summaryHost)return;
  const findingsHost=document.getElementById("gov-findings-host");
  const detailHost=document.getElementById("gov-detail-host");
  const hypothesisHost=document.getElementById("gov-hypothesis-host");
  if(govAudit.loading || govAudit.error || !govBundle || govAudit.dir!==govWork.dir){
    const html=govAudit.loading?'<div class="gov-empty-state" role="status"><b>正在读取调查记录…</b><span>等待当前目标的审计包与证据。</span></div>':
      govAudit.error?'<div class="gov-empty-state" role="status"><b>调查记录读取失败</b><span>未确认记录，不表示目标没有缺陷。</span></div>':
      govSummaryHtml({});
    govSetHtml(summaryHost,html);
    if(findingsHost){findingsHost.innerHTML="";findingsHost._govToolbarKey="";}
    if(detailHost){detailHost.innerHTML="";detailHost._govIdentity="";}
    govSetHtml(hypothesisHost,"");
    return;
  }
  const findings=Array.isArray(govBundle.findings)?govBundle.findings:[];
  govSetHtml(summaryHost,govSummaryHtml({dir:govWork.dir,bundle:govBundle,findings}));
  govSetHtml(hypothesisHost,shadowCandidatesHtml(govAudit.chain));
  if(govWork.finding&&!findings.some(f=>f.finding_id===govWork.finding))govWork.finding="";
  const selected=findings.find(f=>f.finding_id===govWork.finding)||null;
  const visible=filterFindings(findings,govWork);
  if(findingsHost){
    const key=JSON.stringify([govWork.dir,govWork.severity,govWork.unhandled]);
    if(findingsHost._govToolbarKey!==key||!findingsHost.querySelector("#gov-findings-list")){
      findingsHost._govToolbarKey=key;
      const sev={high:0,medium:0,low:0,unknown:0};
      for(const f of findings)sev[["high","medium","low"].includes(f.severity)?f.severity:"unknown"]+=1;
      findingsHost.innerHTML='<div class="gov-investigation-list-head"><h2>已登记发现</h2><span>按严重度排序</span></div><div id="gov-findings-toolbar">'+findingsToolbarHtml(govWork,{visible:visible.length,total:findings.length,high:sev.high,medium:sev.medium,low:sev.low,unknown:sev.unknown})+'</div><div id="gov-findings-list"></div>';
    }
    paintGovFindingsResults();
  }
  // Preserve operator input during unrelated list filters and polling.
  const identity=JSON.stringify([govWork.dir,govWork.finding,govAudit.seq]);
  if(detailHost&&detailHost._govIdentity!==identity){
    detailHost._govIdentity=identity;
    detailHost.innerHTML=findingDetailHtml(govWork.dir,selected,{
      repairable:(govBundle.target||{}).profile!=="artifact"
    })+govAuditEvidenceHtml(selected);
  }
}

function paintGovFindingsResults() {
  const list = document.getElementById("gov-findings-list");
  if (!list || !govBundle) return;
  const findings = Array.isArray(govBundle.findings) ? govBundle.findings : [];
  govSetHtml(list,findingsTableHtml(govWork.dir, findings, govWork, govWork.finding));
  const count = document.getElementById("gov-findings-count");
  if (count) {
    const visible = filterFindings(findings, govWork);
    count.textContent = `${num(visible.length)} / ${num(findings.length)}`;
  }
}

function govJobCardHtml(job) {
  const state = ({done:"完成",failed:"失败",pending:"待批准",queued:"排队",running:"执行中",rejected:"已拒绝"})[job.status] || "状态未确认";
  const open = job.status === "done" && job.audit_id
    ? `<button class="gov-wb-button quiet" type="button" data-gov-hist="${esc(job.audit_id)}">查看结果 →</button>` : "";
  const channel = job.run_id
    ? `<button class="gov-wb-button quiet" type="button" data-gov-run-focus="${esc(job.run_id)}">频道 →</button>` : "";
  const evidence = job.status==="done" && job.audit_id
    ? `<details class="gov-evidence-details" data-activity-key="evidence-${esc(job.run_id||job.job_id)}"><summary>审计事件与工具记录</summary>
       <button class="gov-wb-button quiet" type="button" data-gov-load-events="${esc(job.run_id||job.job_id)}">${job.eventState==="loading"?"读取中…":job.eventChain?"重新读取":"读取已存事件"}</button>
       ${evidenceActivityHtml(job.eventChain,job.eventState)}</details>` : "";
  return `<article class="gov-job is-${esc(job.status||"unknown")}">
    <div class="gov-job-head"><b>${esc(job.target||"")}</b><span class="gov-run-source">对话</span><span class="gov-job-state">${esc(state)}${job.poll_stale?" · 上次记录":""}</span></div>
    ${runActivityHtml(job,job.bot_id||"auditor")}
    ${evidence}
    <div class="gov-job-actions">${open}${channel}</div></article>`;
}
async function loadGovJobEvents(id) {
  const job=govJobs.get(id);
  if(!job||job.status!=="done"||!job.audit_id||job.eventState==="loading")return;
  const audit=job.audit_id;
  job.eventState="loading";
  paintGovDialog();paintGovActivity();
  try {
    const response=await fetch("/api/audit/chain/"+encodeURIComponent(audit),{cache:"no-store"});
    if(!response.ok)throw new Error("chain unavailable");
    const chain=await response.json();
    if(job.audit_id!==audit)return;
    job.eventChain=chain;job.eventState="loaded";
  } catch {job.eventChain=null;job.eventState="error";}
  paintGovDialog();paintGovActivity();
}

function paintGovActivity() {
  const host = document.getElementById("gov-activity");
  if (!host) return;
  const jobs = [...govJobs.values()]
    .sort((a, b) => String(b.job_id).localeCompare(String(a.job_id)))
    .map(govJobCardHtml)
    .join("");
  const html=govWork.inspector+jobs;
  if(host._govLastHtml!==html){
    const opened=new Set([...host.querySelectorAll("details[open][data-activity-key]")].map(el=>el.dataset.activityKey));
    host.innerHTML=html;host._govLastHtml=html;
    for(const el of host.querySelectorAll("details[data-activity-key]"))if(opened.has(el.dataset.activityKey))el.open=true;
    hydrateDoodles(host);
  }
  host.hidden = !host.innerHTML;
}

/* 治理历史 / 卡片 → 合并后的审计台选中该 bundle。审计台是独立 view，
   不再经过 govSurface；深链先写 hash，再由 renderGovAudit 统一预选。 */
function openGovRecord(dir) {
  const d = String(dir || "").trim();
  if (!d) return;
  govWork.dir = d;
  govWork.finding = "";
  govWork.inspector = "";
  // 独立审计台（深链 /#/audit/<dir>）里继续就地换目标；
  // 其他地方一律在治理对话右侧打开调查分栏，不再跳走。
  if (store.mode === "audit") {
    loadGovAuditBundle(d);
    return;
  }
  openGovAuditPane(d);
}

function showGovChain(dir, surface = "dialog") {
  const d = String(dir || "").trim();
  if (!d) {
    showGovSurface(surface);
    toast("用法：/链 <audit_id>（如 /链 evox.app-2026-11-08-5c093a）");
    return;
  }
  showGovSurface(surface);
  const slot=surface==="dialog"?beginGovResponse(`/链 ${d}`, "正在读取证据链…"):null;
  const epoch=govDialogEpoch;
  (async () => {
    try {
      const r = await fetch("/api/audit/chain/" + encodeURIComponent(d), { cache: "no-store" });
      const chain = await r.json().catch(() => ({}));
      if (!r.ok) throw new Error(chain.error || `HTTP ${r.status}`);
      const html = chainCardHtml(d, chain);
      if (surface === "dialog") { if(epoch===govDialogEpoch)finishGovResponse(slot,{kind:"card",html}); }
      else {
        govWork.inspector = html;
        paintGovActivity();
      }
    } catch (error) {
      if (surface === "dialog" && epoch===govDialogEpoch) {
        finishGovResponse(slot,{ kind: "card", html: govDialogErrorHtml("链查询失败：" + error.message) });
      }
      toast("链查询失败：" + error.message);
    }
  })();
}

function showGovJudgments(surface = "dialog") {
  showGovSurface(surface);
  const slot=surface==="dialog"?beginGovResponse("/判断", "正在读取判断记录…"):null;
  const epoch=govDialogEpoch;
  (async () => {
    try {
      const r = await fetch("/api/review-profile", { cache: "no-store" });
      const profile = await r.json().catch(() => ({}));
      if (!r.ok) throw new Error(profile.error || `HTTP ${r.status}`);
      const html = judgmentsCardHtml(profile);
      if (surface === "dialog") { if(epoch===govDialogEpoch)finishGovResponse(slot,{kind:"card",html}); }
      else {
        govWork.inspector = html;
        paintGovActivity();
      }
    } catch (error) {
      if (surface === "dialog" && epoch===govDialogEpoch) {
        finishGovResponse(slot,{ kind: "card", html: govDialogErrorHtml("判断汇总失败：" + error.message) });
      }
      toast("判断汇总失败：" + error.message);
    }
  })();
}

/* 团队面：Bot 花名册 + 派活 + 团队频道。Phase A 只有审计员/复核员，
   运行事实由 /api/gov/bots 与 /api/gov/runs 提供；不做共享凭据。 */
function paintGovTeam() {
  if (!govActive()) return;
  const summaryHost = document.getElementById("gov-team-summary");
  if (!summaryHost) return;
  summaryHost.innerHTML = (govTeam.stale ? '<p class="gov-activity-note" role="status">团队状态暂不可用，以下为上次记录。</p>' : "") + govBotSummaryHtml(govTeam.bots);
  document.getElementById("gov-team-roster")?.classList.toggle("gov-team-stale",govTeam.stale);
  const rosterHost = document.getElementById("gov-team-roster");
  const dispatchHost = document.getElementById("gov-team-dispatch");
  // 频道宿主住在 rail-body（rail 在 #main 之外，renderMain 不会销毁它）。
  // renderRail 等其它消费者覆盖 rail-body 后宿主消失，这里按需重建。
  let channelHost = document.getElementById("gov-team-channel");
  if (!channelHost) {
    const railBody = document.getElementById("rail-body");
    if (!railBody) return;
    railBody.innerHTML = '<div id="gov-team-channel" class="gov-team-channel" aria-live="polite"></div>';
    channelHost = document.getElementById("gov-team-channel");
  }
  if (rosterHost) {
    rosterHost.innerHTML = govTeam.loaded
      ? govBotRosterHtml(govTeam.bots)
      : `<div class="gov-loading dim">正在读取团队…</div>`;
  }
  if (dispatchHost) {
    // 轮询期间不要重绘派活表单：会把操作员正在输入的目标清空。
    const signature = govTeam.bots.map(bot => bot.id).join(",") + "|" + govBotSelected;
    if (dispatchHost.dataset.govSig !== signature) {
      dispatchHost.innerHTML = govTeam.loaded && govTeam.bots.length
        ? govBotDispatchHtml(govTeam.bots, govBotSelected)
        : "";
      dispatchHost.dataset.govSig = signature;
    }
  }
  if (channelHost) {
    const html=govTeam.loaded
      ? govBotChannelHtml(govTeam.runs.map(run=>({...run,poll_stale:govTeam.stale})), govTeam.bots, govTeam.explanations)
      : '<div class="gov-loading dim">正在读取团队频道…</div>';
    if(channelHost._govLastHtml!==html){
      const opened=new Set([...channelHost.querySelectorAll("details[open][data-activity-key]")].map(el=>el.dataset.activityKey));
      channelHost.innerHTML=html;channelHost._govLastHtml=html;
      for(const el of channelHost.querySelectorAll("details[data-activity-key]"))if(opened.has(el.dataset.activityKey))el.open=true;
      hydrateDoodles(channelHost);
    }
  }
  const routineListHost = document.getElementById("gov-routine-list-host");
  if (routineListHost) {
    routineListHost.innerHTML = govTeam.loaded
      ? govBotRoutinesHtml(govTeam.bots)
      : `<div class="gov-loading dim">正在读取排程…</div>`;
  }
  const routineFormHost = document.getElementById("gov-routine-form-host");
  if (routineFormHost) {
    const signature = govTeam.bots.map(bot => bot.id).join(",") + "|" + govRoutineSelected;
    if (routineFormHost.dataset.govSig !== signature) {
      routineFormHost.innerHTML = govTeam.loaded && govTeam.bots.length
        ? govBotRoutineFormHtml(govTeam.bots, govRoutineSelected)
        : "";
      routineFormHost.dataset.govSig = signature;
    }
  }
  const swarmFormHost = document.getElementById("gov-swarm-form-host");
  if (swarmFormHost && !swarmFormHost.innerHTML.trim()) {
    swarmFormHost.innerHTML = govSwarmFormHtml();
  }
  const swarmListHost = document.getElementById("gov-swarm-list-host");
  if (swarmListHost) {
    swarmListHost.innerHTML = govTeam.loaded
      ? govSwarmListHtml(govTeam.swarms)
      : `<div class="gov-loading dim">正在读取蜂群…</div>`;
  }
  const plansHost = document.getElementById("gov-plans-list-host");
  if (plansHost) {
    plansHost.innerHTML = govTeam.loaded
      ? govPlanListHtml(govTeam.plans, { busy: !!govTeam.planBusy })
      : `<div class="gov-loading dim">正在读取计划…</div>`;
  }
  hydrateDoodles(summaryHost);
}

async function loadGovTeam() {
  const seq = ++govTeamSeq;
  try {
    const [botsResponse, runsResponse, swarmsResponse] = await Promise.all([
      fetch("/api/gov/bots", { cache: "no-store" }),
      fetch("/api/gov/runs?limit=40", { cache: "no-store" }),
      fetch("/api/gov/swarms?limit=10", { cache: "no-store" }),
    ]);
    if(!botsResponse.ok||!runsResponse.ok||!swarmsResponse.ok)throw new Error("team data unavailable");
    const plansResponse = await fetch("/api/gov/plans?limit=10", { cache: "no-store" });
    const [botsData,runsData,swarmsData]=await Promise.all([botsResponse.json(),runsResponse.json(),swarmsResponse.json()]);
    if(!Array.isArray(botsData.bots)||!Array.isArray(runsData.runs)||!Array.isArray(swarmsData.swarms))throw new Error("invalid team data");
    // Plan list is optional: an older backend without the route must not
    // break the team surface.
    const plansData = plansResponse.ok ? await plansResponse.json().catch(() => null) : null;
    if (seq !== govTeamSeq) return;
    govTeam.bots = Array.isArray(botsData.bots) ? botsData.bots : [];
    govTeam.runs = Array.isArray(runsData.runs) ? runsData.runs : [];
    govTeam.explanations = runsData.explanations || {};
    govTeam.swarms = Array.isArray(swarmsData.swarms) ? swarmsData.swarms : [];
    govTeam.plans = plansData && Array.isArray(plansData.plans) ? plansData.plans : [];
    govTeam.loaded = true;
    govTeam.stale = false;
    if (!govTeam.bots.some(bot => bot.id === govBotSelected) && govTeam.bots[0]) {
      govBotSelected = govTeam.bots[0].id;
    }
    if (!govTeam.bots.some(bot => bot.id === govRoutineSelected) && govTeam.bots[0]) {
      govRoutineSelected = govTeam.bots[0].id;
    }
    const signature = JSON.stringify([govTeam.bots, govTeam.runs, govTeam.explanations, govTeam.swarms, govTeam.plans, govTeam.stale]);
    if (govActive() && govSurface === "team" && signature !== govTeamSig) {
      govTeamSig = signature;
      paintGovTeam();
    }
  } catch {
    if (seq !== govTeamSeq) return;
    govTeam.stale=true;
    govTeamSig="";
    if (govActive() && govSurface === "team") paintGovTeam();
  }
}

function stopGovTeamPoll() {
  if (!govTeamTimer) return;
  clearInterval(govTeamTimer);
  govTeamTimer = null;
}

function scheduleGovTeamPoll() {
  if (govTeamTimer) return;
  // 常驻团队需要感知后台 routine 触发，空闲时也要轻量轮询。
  govTeamTimer = setInterval(async () => {
    if (!govActive() || govSurface !== "team") {
      clearInterval(govTeamTimer);
      govTeamTimer = null;
      return;
    }
    await loadGovTeam();
  }, 5000);
}

function syncGovBotDispatch() {
  const select = document.getElementById("gov-bot-select");
  const input = document.getElementById("gov-bot-target");
  if (!select) return;
  govBotSelected = select.value;
  const bot = govTeam.bots.find(item => item.id === govBotSelected);
  if (input) {
    input.placeholder = bot && (bot.id === "verifier" || bot.id === "analyst")
      ? "审计 id（留空 = 最新一次）"
      : "相对于工作区根目录的目标路径";
  }
  const host = document.getElementById("gov-team-dispatch");
  if (host) host.dataset.govSig = govTeam.bots.map(item => item.id).join(",") + "|" + govBotSelected;
}

/* 团队「派活」的唯一主入口：用户描述需求，模型判断角色/动作并给提案；
   不在页面里让用户先选 Bot 或动作。旧的显式表单只留在「高级」折叠里。 */
function startGovIntent(text) {
  const value = String(text || "").trim();
  if (!value) { toast("描述你想让团队做什么"); return; }
  if (govChat.streaming) { toast("治理对话正在回答，稍等片刻"); return; }
  if (!(health && health.live)) { toast("治理服务未连接"); return; }
  ++caseRequest;
  govDialogEpoch += 1;
  govDialog.length = 0;
  govChat.workCase = null;
  govChat.thread = { id: null, title: "", messages: [] };
  govChat.dismissed.clear();
  govChat.busy.clear();
  closeGovPicker();
  closeGovAuditPane();
  showGovSurface("dialog");
  const ta = document.getElementById("composer-ta");
  if (ta) { ta.value = ""; autosize(ta); paintGovInput(); }
  sendGovChat(value);
}

async function startGovBotRun() {
  const select = document.getElementById("gov-bot-select");
  const input = document.getElementById("gov-bot-target");
  const botId = select ? select.value : govBotSelected;
  const bot = govTeam.bots.find(item => item.id === botId);
  if (!bot) { toast("团队还没加载完成"); return; }
  const target = input ? input.value.trim() : "";
  const targetMd = document.getElementById("gov-bot-target-md")?.value.trim() || "";
  const osvSnapshot = document.getElementById("gov-bot-osv-snapshot")?.value.trim() || "";
  try {
    const response = await fetch("/api/gov/runs", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        bot_id: botId, target, source: "team",
        ...(targetMd ? { target_md: targetMd } : {}),
        ...(osvSnapshot ? { osv_snapshot: osvSnapshot } : {}),
      }),
    });
    const data = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(data.error || `HTTP ${response.status}`);
    if (input) input.value = "";
    const mdInput = document.getElementById("gov-bot-target-md");
    if (mdInput) mdInput.value = "";
    const osvInput = document.getElementById("gov-bot-osv-snapshot");
    if (osvInput) osvInput.value = "";
    toast(`${bot.name} 已接活`);
    await loadGovTeam();
    refreshGovHistory();
    scheduleGovTeamPoll();
  } catch (error) {
    toast("派活失败：" + error.message);
  }
}

/* 对话卡的「频道 →」：切到团队面，定位并高亮同一条 run。 */
async function focusGovRun(runId) {
  const id = String(runId || "").trim();
  if (!id) return;
  showGovSurface("team");
  if (!railOpen) setChromeState({ rail: true });
  try {
    await loadGovTeam();
  } catch { /* 频道会显示加载失败的空态，不阻断导航 */ }
  const deadline = Date.now() + 2500;
  while (Date.now() < deadline) {
    const card = [...document.querySelectorAll("[data-gov-run-card]")]
      .find(el => el.dataset.govRunCard === id);
    if (card) {
      card.scrollIntoView({ block: "center", behavior: "smooth" });
      card.classList.add("is-focus");
      setTimeout(() => card.classList.remove("is-focus"), 2400);
      return;
    }
    await new Promise(resolve => setTimeout(resolve, 60));
  }
  toast("这条运行还没出现在频道，稍后再看");
}

/* 发现卡 / 链卡的「频道 →」：按 audit id 找到对应运行，再定位同一张卡。 */
async function focusGovRunByAudit(auditId) {
  const target = String(auditId || "").trim();
  if (!target) return;
  showGovSurface("team");
  try {
    await loadGovTeam();
  } catch { /* 频道会显示加载失败的空态，不阻断导航 */ }
  let run = (govTeam.runs || []).find(item => item.audit_id === target);
  if (!run) {
    try {
      const r = await fetch("/api/gov/runs?limit=200", { cache: "no-store" });
      const data = r.ok ? await r.json() : { runs: [] };
      run = (data.runs || []).find(item => item.audit_id === target);
    } catch { /* 找不到时给可见提示 */ }
  }
  if (!run) {
    toast("这条审计还没有对应的运行卡");
    return;
  }
  await focusGovRun(run.run_id);
}

async function startGovSwarm() {
  const textarea = document.getElementById("gov-swarm-targets");
  const select = document.getElementById("gov-swarm-concurrency");
  const targetMd = document.getElementById("gov-swarm-target-md")?.value.trim() || "";
  const osvSnapshot = document.getElementById("gov-swarm-osv-snapshot")?.value.trim() || "";
  const targets = String(textarea?.value || "")
    .split(/\r?\n/).map(item => item.trim()).filter(Boolean);
  if (!targets.length) {
    toast("每行填一个目标，再发起蜂群");
    textarea?.focus();
    return;
  }
  try {
    const response = await fetch("/api/gov/swarms", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        targets,
        max_concurrency: Number(select?.value || 2),
        ...(targetMd ? { target_md: targetMd } : {}),
        ...(osvSnapshot ? { osv_snapshot: osvSnapshot } : {}),
      }),
    });
    const data = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(data.error || `HTTP ${response.status}`);
    if (textarea) textarea.value = "";
    const mdInput = document.getElementById("gov-swarm-target-md");
    if (mdInput) mdInput.value = "";
    const osvInput = document.getElementById("gov-swarm-osv-snapshot");
    if (osvInput) osvInput.value = "";
    toast(`蜂群已发起 · ${targets.length} 个目标`);
    await loadGovTeam();
    refreshGovHistory();
  } catch (error) {
    toast("蜂群发起失败：" + error.message);
  }
}

async function govSwarmAction(swarmId, action) {
  try {
    const response = await fetch(
      `/api/gov/swarms/${encodeURIComponent(swarmId)}/${action}`,
      { method: "POST" });
    const data = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(data.error || `HTTP ${response.status}`);
    toast(action === "cancel" ? "已停止蜂群排队" : "失败目标已重新排队");
    await loadGovTeam();
  } catch (error) {
    toast("蜂群操作失败：" + error.message);
  }
}

function govFixChecksHtml(fix) {
  const checks = (fix.verdict && fix.verdict.checks) || [];
  if (!checks.length) return "";
  const rows = checks.map(check => {
    const tone = check.passed ? "ok" : "bad";
    const detail = check.error || (check.stderr_tail || "").trim().split("\n").slice(-2).join(" ");
    return `<li class="gov-fix-check ${tone}"><span>${check.passed ? "✓" : "×"}</span>`
      + `<b>${esc(check.name || "")}</b><em>${esc(check.outcome || "")} · exit ${check.exit_code === null ? "—" : check.exit_code}</em>`
      + (detail ? `<small>${esc(detail.slice(0, 240))}</small>` : "") + "</li>";
  }).join("");
  return `<ul class="gov-fix-checks">${rows}</ul>`;
}

function govFixHashesHtml(fix) {
  const rows = [
    ["baseline", fix.baseline_tree_hash],
    ["candidate", fix.candidate_tree_hash],
    ["patch", fix.patch_sha256],
    ["contract", fix.contract_digest],
    ["evidence", fix.evidence_digest],
  ].filter(([, value]) => value);
  if (!rows.length) return "";
  return `<div class="gov-fix-hashes">` + rows.map(([label, value]) =>
    `<span><b>${esc(label)}</b><code>${esc(String(value).slice(0, 16))}</code></span>`).join("") + "</div>";
}

function govFixResultHtml(fix) {
  const files = (fix.files || []).map(file => `<code>${esc(file)}</code>`).join(" ");
  const work = fix.work_run_id
    ? `<button class="gov-wb-button quiet" type="button" data-run-open="${esc(fix.work_run_id)}">打开 Work 运行 →</button>`
    : "";
  const verdict = fix.verdict || {};
  const reasons = (verdict.reasons || []).map(item => `<li>${esc(item)}</li>`).join("");
  const limitations = (fix.limitations || []).map(item => `<li>${esc(item)}</li>`).join("");
  const caseInfo = fix.case || {};
  const defect = caseInfo.defect || {};
  const controls = fix.status === "verified"
    ? `<div class="gov-fix-actions">
        <button class="gov-wb-button strong" type="button" data-gov-fix-approve="${esc(fix.id)}">批准并应用</button>
        <button class="gov-wb-button quiet" type="button" data-gov-fix-reject="${esc(fix.id)}">拒绝</button>
      </div>`
    : fix.status === "unknown"
      ? `<div class="gov-fix-actions"><button class="gov-wb-button quiet" type="button" data-gov-fix-reject="${esc(fix.id)}">拒绝</button></div>`
      : "";
  const binding = (caseInfo.verification || {}).binding || {};
  const bindingLine = binding.basis
    ? `<p class="dim">行为绑定：${esc(binding.basis)}${binding.anchor && binding.anchor.file ? ` · ${esc(binding.anchor.file)}:${esc(String(binding.anchor.line || ""))}` : ""}${binding.status ? ` · ${esc(binding.status)}` : ""}</p>`
    : "";
  const nextSteps = (verdict.next_steps || []).map(item => `<li>${esc(item)}</li>`).join("");
  const evidence = `${govFixChecksHtml(fix)}${govFixHashesHtml(fix)}${bindingLine}`
    + (reasons ? `<ul class="gov-fix-reasons">${reasons}</ul>` : "")
    + (nextSteps ? `<ul class="gov-fix-next">${nextSteps}</ul>` : "")
    + (limitations ? `<p class="dim">限制：${esc((fix.limitations || []).join(" · "))}</p>` : "");
  const patchPreview = fix.patch_preview
    ? `<details class="gov-fix-preview"><summary>候选补丁</summary><pre>${esc(fix.patch_preview)}</pre></details>`
    : "";

  if (fix.status === "delegated") {
    const state = fix.work_status ? ` · ${esc(fix.work_status)}` : "";
    return `<p>Work 修复运行 <code>${esc(fix.work_run_id || "")}</code>${state}，正在隔离副本生成补丁…</p>
      <p class="dim">完成后会先跑缺陷复现、候选验证、回归与负对照；原目录尚未改动。</p>${work}`;
  }
  if (fix.status === "delegation_failed") {
    return `<div class="gov-dialog-error">${esc(fix.error || "Work 修复失败")}</div>${work}`;
  }
  if (fix.status === "verified") {
    return `<p><span class="gov-fix-verdict ok">ACCEPT</span> 独立验收通过 · ${files || "无文件"}</p>
      <p class="dim">缺陷来源：${esc(defect.category || "")} · ${esc(defect.root_cause_group || "")}；基线树与候选树已绑定。</p>
      ${evidence}${controls}${patchPreview}${work}`;
  }
  if (fix.status === "unknown") {
    return `<p><span class="gov-fix-verdict warn">UNKNOWN</span> 证据不足，不能批准 · ${files || "无文件"}</p>
      ${evidence}${controls}${patchPreview}`;
  }
  if (fix.status === "rejected") {
    return `<p><span class="gov-fix-verdict bad">REJECT</span> 候选被独立验收拒绝 · ${files || "无文件"}</p>
      ${evidence}${patchPreview}`;
  }
  if (fix.status === "recovery_required") {
    return `<p><span class="gov-fix-verdict bad">RECOVERY_REQUIRED</span> 应用状态需要人工对账</p>
      <div class="gov-dialog-error">${esc(fix.error || "")}</div>${evidence}`;
  }
  if (fix.status === "applying") {
    return `<p>应用状态未知，正在与真实目标内容对账…</p>${evidence}`;
  }
  if (fix.status === "applied") {
    const receipt = fix.apply_receipt || {};
    const rerun = fix.reaudit_run_id
      ? `<button class="gov-wb-button quiet" type="button" data-gov-run-focus="${esc(fix.reaudit_run_id)}">查看复扫运行 →</button>`
      : "";
    const error = fix.reaudit_error
      ? `<p class="gov-dialog-error">${esc(fix.reaudit_error)}</p>` : "";
    return `<p><span class="gov-fix-verdict ok">APPLIED</span> 已按验收内容写回 · ${files || "无文件"}</p>
      ${govFixHashesHtml(fix)}
      <p class="dim">apply receipt：${esc(receipt.applied_at || "")} · target ${esc(String(receipt.target_tree_hash || "").slice(0, 16))}</p>
      ${rerun}${error}`;
  }
  return `<p>${esc(fix.status || "未知状态")}</p>${evidence}`;
}

// Retrieving history is read-only. Refresh only the chosen repair.
function sameFinding(box, fix) {
  return fix && fix.audit_dir === box.dataset.dir && fix.finding_id === box.dataset.finding;
}

async function listRepairs(button) {
  const box = button.closest(".gov-fix-box");
  const host = box.querySelector("[data-fix-list]");
  button.disabled = true;
  try {
    const {items} = await readGovJson("/api/gov/fix-index");
    host.innerHTML = items.filter(fix => sameFinding(box, fix)).map(fix =>
      `<button class="gov-wb-button quiet" data-fix-read="${esc(fix.id)}">${esc(fix.id)} · ${esc(fix.status)}</button>`
    ).join("") || "最近 200 条记录中没有此发现的修复。";
  } catch (error) { host.textContent = error.message; }
  finally { button.disabled = false; }
}

function pollGovFix(box, fixId, preview = false) {
  const result = box?.querySelector(".gov-fix-result");
  if (!result || !fixId) return;
  const ticket = box._fixRequest = Symbol();
  const current = () => box.isConnected && box._fixRequest === ticket;
  const retry = `<button class="gov-wb-button quiet" data-fix-refresh="${esc(fixId)}">继续核验此修复</button>`;
  let tries = 0;
  async function tick() {
    if (!current()) return;
    const path = "/api/gov/fixes/" + encodeURIComponent(fixId);
    try {
      const {fix} = await readGovJson(preview ? path : path + "/refresh", preview ? {} : {method:"POST"});
      if (!current()) return;
      if (!sameFinding(box, fix) || fix.id !== fixId) {
        result.textContent = "修复记录与当前发现不匹配，已停止。";
        return;
      }
      result.innerHTML = govFixResultHtml(fix);
      if (!["delegated", "applying", "approved"].includes(fix.status)) return;
      if (preview || ++tries >= 60) {
        result.insertAdjacentHTML("beforeend", retry);
        return;
      }
      setTimeout(tick, 3000);
    } catch {
      if (current()) result.innerHTML = "状态未知，请核对后继续。" + retry;
    }
  }
  if (preview) result.textContent = "正在读取修复记录…";
  tick();
}

async function startGovFixDelegate(button) {
  const box = button.closest(".gov-fix-box");
  const result = box?.querySelector(".gov-fix-result");
  const dir = box?.dataset.dir || "";
  const findingId = box?.dataset.finding || "";
  const input = box?.querySelector(".gov-fix-verification");
  const verification = input?.value.trim() || "";
  const regression = box?.querySelector(".gov-fix-regression")?.value.trim() || "";
  const negativeControl = box?.querySelector(".gov-fix-negative")?.value.trim() || "";
  const baselineSignal = box?.querySelector(".gov-fix-signal")?.value.trim() || "";
  const behaviorConfirmed = !!box?.querySelector(".gov-fix-confirmed")?.checked;
  if (!verification) {
    toast("先填写缺陷验证命令");
    input?.focus();
    return;
  }
  if (box._creating) return;
  box._creating = true;
  box._fixRequest = null;
  result.textContent = "正在提交…";
  button.disabled = true;
  try {
    const response = await fetch("/api/gov/fixes", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        audit_id: dir, finding_id: findingId, verification,
        regression, negative_control: negativeControl,
        baseline_signal: baselineSignal, behavior_confirmed: behaviorConfirmed,
      }),
    });
    const data = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(data.error || `HTTP ${response.status}`);
    const fix = data.fix || {};
    if (result) result.innerHTML = govFixResultHtml(fix);
    toast("已派 Work 修复 · 在隔离副本生成补丁");
    if (fix.status === "delegated") pollGovFix(box, fix.id);
  } catch (error) {
    if (result) result.innerHTML = `<div class="gov-dialog-error">${esc(error.message)}</div>`;
    toast("派 Work 修复失败：" + error.message);
  } finally {
    box._creating = false;
    button.disabled = false;
  }
}

async function submitGovFix(button) {
  const box = button.closest(".gov-fix-box");
  const result = box?.querySelector(".gov-fix-result");
  const dir = box?.dataset.dir || "";
  const findingId = box?.dataset.finding || "";
  const patch = box?.querySelector(".gov-fix-patch")?.value || "";
  const verification = box?.querySelector(".gov-fix-verification")?.value.trim() || "";
  const regression = box?.querySelector(".gov-fix-regression")?.value.trim() || "";
  const negativeControl = box?.querySelector(".gov-fix-negative")?.value.trim() || "";
  const baselineSignal = box?.querySelector(".gov-fix-signal")?.value.trim() || "";
  const behaviorConfirmed = !!box?.querySelector(".gov-fix-confirmed")?.checked;
  if (!patch.trim()) { toast("先粘贴修复补丁"); return; }
  if (!verification) { toast("先填写缺陷验证命令"); return; }
  if (box._creating) return;
  box._creating = true;
  box._fixRequest = null;
  result.textContent = "正在提交…";
  button.disabled = true;
  try {
    const response = await fetch("/api/gov/fixes", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        audit_id: dir, finding_id: findingId, patch,
        verification, regression, negative_control: negativeControl,
        baseline_signal: baselineSignal, behavior_confirmed: behaviorConfirmed,
      }),
    });
    const data = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(data.error || `HTTP ${response.status}`);
    if (result) result.innerHTML = govFixResultHtml(data.fix || {});
    const status = (data.fix || {}).status;
    toast(status === "verified" ? "独立验收通过，等待批准"
      : status === "rejected" ? "独立验收拒绝"
      : status === "unknown" ? "证据不足，裁决 UNKNOWN"
      : "补丁已进入验收");
  } catch (error) {
    if (result) result.innerHTML = `<div class="gov-dialog-error">${esc(error.message)}</div>`;
    toast("补丁验证失败：" + error.message);
  } finally {
    box._creating = false;
    button.disabled = false;
  }
}

async function decideGovFix(button, approve) {
  const fixId = button.dataset.govFixApprove || button.dataset.govFixReject || "";
  const result = button.closest(".gov-fix-box")?.querySelector(".gov-fix-result");
  if (!fixId) return;
  button.disabled = true;
  try {
    const response = await fetch(
      `/api/gov/fixes/${encodeURIComponent(fixId)}/${approve ? "approve" : "reject"}`,
      { method: "POST" });
    const data = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(data.error || `HTTP ${response.status}`);
    if (result) result.innerHTML = govFixResultHtml(data.fix || {});
    if (approve) {
      const fix=data.fix||{};
      toast(fix.status==="applied"?(fix.reaudit_run_id?"补丁已应用 · 已发起复扫":"补丁已应用"):
        fix.status==="recovery_required"?"应用状态需要人工对账":"已提交批准 · 等待实际应用结果");
      if(fix.status==="applying")pollGovFix(button.closest(".gov-fix-box"),fix.id||fixId);
      refreshGovHistory();
    } else {
      toast("补丁已拒绝");
    }
  } catch (error) {
    if (result) result.innerHTML = `<div class="gov-dialog-error">${esc(error.message)}</div>`;
    toast("修复操作失败：" + error.message);
  } finally {
    button.disabled = false;
  }
}

async function startGovRoutine() {
  const botSelect = document.getElementById("gov-routine-bot");
  const targetInput = document.getElementById("gov-routine-target");
  const frequency = document.getElementById("gov-routine-frequency");
  const time = document.getElementById("gov-routine-time");
  const botId = botSelect ? botSelect.value : govRoutineSelected;
  const bot = govTeam.bots.find(item => item.id === botId);
  if (!bot) { toast("团队还没加载完成"); return; }
  try {
    const response = await fetch("/api/gov/routines", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        bot_id: botId,
        target: targetInput ? targetInput.value.trim() : "",
        frequency: frequency ? frequency.value : "每天",
        time: time ? time.value : "09:00",
      }),
    });
    const data = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(data.error || `HTTP ${response.status}`);
    govRoutineSelected = botId;
    if (targetInput) targetInput.value = "";
    toast(`${bot.name} 的排程已创建`);
    await loadGovTeam();
  } catch (error) {
    toast("添加排程失败：" + error.message);
  }
}

async function setGovRoutineEnabled(routineId, enabled, checkbox) {
  try {
    const response = await fetch(`/api/gov/routines/${encodeURIComponent(routineId)}/toggle`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ enabled }),
    });
    const data = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(data.error || `HTTP ${response.status}`);
    toast(enabled ? "排程已启用" : "排程已暂停");
    await loadGovTeam();
  } catch (error) {
    if (checkbox) checkbox.checked = !enabled;
    toast("排程状态更新失败：" + error.message);
  }
}

async function deleteGovRoutine(routineId) {
  try {
    const response = await fetch(`/api/gov/routines/${encodeURIComponent(routineId)}/delete`, {
      method: "POST",
    });
    const data = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(data.error || `HTTP ${response.status}`);
    toast("排程已删除");
    await loadGovTeam();
  } catch (error) {
    toast("删除排程失败：" + error.message);
  }
}

function stopGovBotDetailPoll() {
  if (!govBotDetailTimer) return;
  clearInterval(govBotDetailTimer);
  govBotDetailTimer = null;
}

function paintGovBotDetail() {
  const host = document.getElementById("gov-bot-detail-host");
  if (!host) return;
  host.innerHTML = govBotDetail.loaded && govBotDetail.bot
    ? govBotDetailHtml(govBotDetail.bot, govBotDetail.runs)
    : `<div class="gov-loading dim">正在读取 Bot 详情…</div>`;
}

async function loadGovBotDetail(force = false) {
  if (!govBotDetailId) return;
  const seq = ++govBotDetailSeq;
  try {
    const [botsResponse, runsResponse] = await Promise.all([
      fetch("/api/gov/bots", { cache: "no-store" }),
      fetch(`/api/gov/runs?bot=${encodeURIComponent(govBotDetailId)}&limit=20`, { cache: "no-store" }),
    ]);
    const botsData = botsResponse.ok ? await botsResponse.json() : { bots: [] };
    const runsData = runsResponse.ok ? await runsResponse.json() : { runs: [] };
    if (seq !== govBotDetailSeq) return;
    const bot = (botsData.bots || []).find(item => item.id === govBotDetailId);
    if (!bot) {
      toast("这个 Bot 不存在");
      showGovSurface("team");
      return;
    }
    govBotDetail.bot = bot;
    govBotDetail.runs = runsData.runs || [];
    govBotDetail.loaded = true;
    const signature = JSON.stringify([bot, govBotDetail.runs]);
    if (force || signature !== govBotDetailSig) {
      govBotDetailSig = signature;
      if (govActive() && govSurface === "bot") paintGovBotDetail();
    }
  } catch {
    if (seq !== govBotDetailSeq) return;
    if (govActive() && govSurface === "bot" && !govBotDetail.loaded) {
      toast("读取 Bot 详情失败");
    }
  }
}

function openGovBotDetail(botId) {
  const id = String(botId || "").trim();
  if (!id) return;
  govBotDetailId = id;
  govBotDetail.bot = null;
  govBotDetail.runs = [];
  govBotDetail.loaded = false;
  govBotDetailSig = "";
  govSurface = "bot";
  renderMode("gov");
}

function renderGovBotDetail() {
  stopGovTeamPoll();
  document.getElementById("tb-title").textContent = "治理台";
  document.getElementById("tb-chips").innerHTML = "";
  setFoot("治理台 · 详情", "");
  renderMain(`<div class="gov-bot-detail-page" id="gov-bot-detail-host"></div>`, { mode: "gov" });
  // 详情是独立任务上下文；关闭团队频道，避免 rail 标题已切到“任务详情”
  // 却仍残留频道空态或上一条运行消息。
  if (railOpen) setChromeState({ rail: false });
  paintGovBotDetail();
  const epoch = viewGate.sequence;
  loadGovBotDetail().then(() => {
    if (epoch !== viewGate.sequence || govSurface !== "bot") return;
    if (govBotDetailTimer) return;
    govBotDetailTimer = setInterval(async () => {
      if (!govActive() || govSurface !== "bot") {
        stopGovBotDetailPoll();
        return;
      }
      await loadGovBotDetail();
    }, 4000);
  });
}

async function saveGovBotSettings() {
  const form = document.getElementById("gov-bot-settings-form");
  if (!form) return;
  const botId = form.dataset.botId || govBotDetailId;
  const limit = document.getElementById("gov-bot-daily-limit");
  const approval = document.getElementById("gov-bot-routine-approval");
  const triage = document.getElementById("gov-bot-triage-mode");
  try {
    const response = await fetch(`/api/gov/bots/${encodeURIComponent(botId)}/settings`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        daily_run_limit: limit ? Number(limit.value) : undefined,
        routine_approval: !!(approval && approval.checked),
        ...(triage ? { triage_mode: triage.value } : {}),
      }),
    });
    const data = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(data.error || `HTTP ${response.status}`);
    toast("Bot 设置已保存");
    await loadGovBotDetail(true);
  } catch (error) {
    toast("保存 Bot 设置失败：" + error.message);
  }
}

/* 动态子代理计划：批准/拒绝/取消都走宿主确认端点；in-flight 期间禁用卡片
   按钮，响应后重新拉取计划事实（不本地推断状态）。 */
async function decideGovPlan(planId, action) {
  if (!planId || govTeam.planBusy) return;
  govTeam.planBusy = planId;
  paintGovTeam();
  try {
    const response = await fetch(
      `/api/gov/plans/${encodeURIComponent(planId)}/${action}`,
      { method: "POST" },
    );
    const data = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(data.error || `HTTP ${response.status}`);
    toast(action === "approve" ? "计划已批准 · 按依赖派发"
      : action === "reject" ? "计划已拒绝" : "已取消计划排队");
  } catch (error) {
    toast("计划操作失败：" + error.message);
  } finally {
    govTeam.planBusy = "";
    await loadGovTeam();
  }
}

async function decideGovRun(runId, approve) {
  try {
    const response = await fetch(
      `/api/gov/runs/${encodeURIComponent(runId)}/${approve ? "approve" : "reject"}`,
      { method: "POST" },
    );
    const data = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(data.error || `HTTP ${response.status}`);
    toast(approve ? "已批准执行" : "已拒绝执行");
    refreshGovHistory();
    if (govActive() && govSurface === "bot") await loadGovBotDetail(true);
    else await loadGovTeam();
  } catch (error) {
    toast("审批失败：" + error.message);
  }
}

/* 治理解释层：模型基于审计包解释发现（非裁决）。按钮即操作员显式动作，
   产物进 governance.sqlite 并在频道渲染，绝不写进审计包。 */
async function explainGovRun(runId) {
  toast("正在生成 AI 解读…");
  try {
    const response = await fetch(`/api/gov/runs/${encodeURIComponent(runId)}/explain`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({}),
    });
    const data = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(data.error || `HTTP ${response.status}`);
    await loadGovTeam();
    toast("AI 解读已生成（非裁决）");
  } catch (error) {
    toast("AI 解读失败：" + error.message);
  }
}

async function teachFromRun(runId) {
  try {
    const response = await fetch("/api/gov/skills", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ run_id: runId }),
    });
    const data = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(data.error || `HTTP ${response.status}`);
    toast(`已生成技能：${data.skill.name}`);
    if (govActive() && govSurface === "bot") await loadGovBotDetail(true);
    else openGovBotDetail(data.skill.bot_id);
  } catch (error) {
    toast("生成技能失败：" + error.message);
  }
}

async function scheduleGovSkill(skillId) {
  const skill = (govBotDetail.bot && govBotDetail.bot.skills || [])
    .find(item => item.id === skillId);
  if (!skill) { toast("技能上下文缺失"); return; }
  try {
    const response = await fetch("/api/gov/routines", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        bot_id: skill.bot_id,
        target: skill.target || "",
        frequency: "每天",
        time: "09:00",
      }),
    });
    const data = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(data.error || `HTTP ${response.status}`);
    toast("已用该技能创建每天 09:00 排程");
    await loadGovBotDetail(true);
  } catch (error) {
    toast("技能排程失败：" + error.message);
  }
}

async function deleteGovSkill(skillId) {
  try {
    const response = await fetch(`/api/gov/skills/${encodeURIComponent(skillId)}/delete`, {
      method: "POST",
    });
    const data = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(data.error || `HTTP ${response.status}`);
    toast("技能已删除");
    await loadGovBotDetail(true);
  } catch (error) {
    toast("删除技能失败：" + error.message);
  }
}

/* rail 模式：trace（任务详情）、channel（治理团队频道）、ledger（发现账本）、
   changes/files（项目运行把代码检查器收进右侧扩展栏）。gov 团队面与
   审计台把各自的流收进右上侧栏；离开这些面由 renderMain/renderRail 恢复
   trace 形态。只写变化项。 */
function setRailMode(mode) {
  const rail = document.querySelector(".rail");
  if (!rail || rail.dataset.railMode === mode) return;
  const previousMode = rail.dataset.railMode;
  rail.dataset.railMode = mode;
  const kicker = rail.querySelector(".rail-kicker");
  const label = mode === "channel" ? "团队频道"
    : mode === "ledger" ? "发现账本"
      : mode === "changes" ? "代码变更"
        : mode === "files" ? "项目文件" : "任务详情";
  if (kicker) kicker.textContent = label;
  rail.setAttribute("aria-label", label);
  const closeButton = rail.querySelector("[data-rail-close]");
  if (closeButton) {
    closeButton.setAttribute("aria-label", `关闭${label}`);
    closeButton.title = `关闭${label}`;
  }
  const railToggle = document.getElementById("rail-toggle");
  if (railToggle) {
    railToggle.setAttribute("aria-label", label);
    railToggle.title = label;
  }
  const tabs = document.getElementById("rail-tabs");
  if (tabs) tabs.hidden = mode !== "trace";
  // 频道不是通用任务详情。离开团队立即回到真实空态，不把旧 Work trace
  // 或频道消息带进治理详情；即使用户再次手动打开 rail，上下文也一致。
  if (previousMode === "channel" && mode === "trace") {
    renderRail(null, { ok: false, reason: "" });
  }
}

function renderGovTeam() {
  stopGovBotDetailPoll();
  document.getElementById("tb-title").textContent = "治理团队";
  document.getElementById("tb-chips").innerHTML = "";
  setFoot("治理台 · 团队", "");
  // 团队频道收进右上角的证据侧栏（rail，双形态：宽屏停靠/窄屏浮层）。
  // 团队面 = 管理面（概要/花名册/派活/排程）；频道流在 rail 里可随时收起。
  renderMain(`<div class="gov-team">
    <header class="gov-dlg-head">
      <div class="gov-wb-intro">
        <p class="eyebrow">GOVERNANCE / TEAM</p>
        <h1 class="page-title">治理团队</h1>
        <p class="page-meta">管理常驻审计、复核与分析角色，安排任务与资源。角色权限独立，操作员保留处置权。</p>
      </div>
    </header>
    <div id="gov-team-summary"></div>
    <div class="gov-team-tabs" role="tablist" aria-label="团队管理">
      <button class="gov-team-tab" type="button" role="tab" data-gov-team-tab="roster" aria-selected="true">常驻角色</button>
      <button class="gov-team-tab" type="button" role="tab" data-gov-team-tab="dispatch" aria-selected="false">派活</button>
      <button class="gov-team-tab" type="button" role="tab" data-gov-team-tab="swarm" aria-selected="false">目标蜂群</button>
      <button class="gov-team-tab" type="button" role="tab" data-gov-team-tab="plans" aria-selected="false">计划</button>
      <button class="gov-team-tab" type="button" role="tab" data-gov-team-tab="routines" aria-selected="false">定时排程</button>
    </div>
    <section class="gov-team-section" data-gov-team-panel="roster">
      <div class="gov-team-section-head"><span>ROSTER</span><b>常驻角色</b></div>
      <div id="gov-team-roster"></div>
    </section>
    <section class="gov-team-section" data-gov-team-panel="dispatch" hidden>
      <div class="gov-team-section-head"><span>DISPATCH</span><b>派活</b></div>
      <div id="gov-team-dispatch"></div>
    </section>
    <section class="gov-team-section" data-gov-team-panel="swarm" hidden>
      <div class="gov-team-section-head"><span>SWARM</span><b>目标蜂群</b></div>
      <div id="gov-swarm-form-host"></div>
      <div id="gov-swarm-list-host"></div>
    </section>
    <section class="gov-team-section" data-gov-team-panel="plans" hidden>
      <div class="gov-team-section-head"><span>PLANS</span><b>动态子代理计划</b></div>
      <div id="gov-plans-list-host"></div>
    </section>
    <section class="gov-team-section" data-gov-team-panel="routines" hidden>
      <div class="gov-team-section-head"><span>ROUTINES</span><b>定时排程</b></div>
      <div id="gov-routine-list-host"></div>
      <div id="gov-routine-form-host"></div>
    </section>
  </div>`, { mode: "gov" });
  setRailMode("channel");
  // Wide screens can dock the channel beside the roster. On narrow screens it
  // is a modal drawer, so only an explicit channel action may open it.
  if (innerWidth > 1180 && !railOpen) setChromeState({ rail: true });
  else if (innerWidth <= 1180 && railOpen) setChromeState({ rail: false });
  paintGovTeam();
  const epoch = viewGate.sequence;
  loadGovTeam().then(() => {
    if (epoch !== viewGate.sequence) return;
    scheduleGovTeamPoll();
  });
}

/* 团队面四个区段收进分段控件：一次只做一个主任务（看名册 / 派活 / 蜂群 /
   排程），其余三段留在 DOM 里但收起——宿主 id 全部保留，paintGovTeam
   的写入路径不变。 */
function setGovTeamTab(name) {
  const root = document.querySelector(".gov-team");
  if (!root || !name) return;
  for (const tab of root.querySelectorAll("[data-gov-team-tab]")) {
    const on = tab.dataset.govTeamTab === name;
    tab.setAttribute("aria-selected", String(on));
    tab.classList.toggle("active", on);
  }
  for (const panel of root.querySelectorAll("[data-gov-team-panel]")) {
    panel.hidden = panel.dataset.govTeamPanel !== name;
  }
}

/* 审计台的目标列表从常驻侧栏改成顶栏选择器：选中目标后收起浮层，
   否则它会一直压在发现列表上方。 */
function closeGovTargetPopover() {
  const pop = document.getElementById("gov-audit-targets");
  if (!pop || pop.hidden) return;
  pop.hidden = true;
  const toggle = document.querySelector("[data-gov-targets-toggle]");
  if (toggle) toggle.setAttribute("aria-expanded", "false");
}

/* 对话面：治理区的默认入口。复用 Work 的输入框与消息骨架，但只接受
   治理命令；响应是控制台印章头像 + 服务端事实卡。 */
document.addEventListener("toggle", event => {
  const panel = event.target;
  if (panel.open && panel.matches?.("[data-case-list]")) loadCases(panel.querySelector("[data-case-rows]"));
}, true);

function renderGovDialog() {
  stopGovTeamPoll();
  stopGovBotDetailPoll();
  document.getElementById("tb-title").textContent = "治理台";
  document.getElementById("tb-chips").innerHTML = "";
  setFoot("治理台 · 控制台", "");
  renderMain(`<div class="gov-dlg">
    <div class="gov-dlg-layout">
      <div class="gov-dlg-col">
        <header class="gov-dlg-head">
          <div class="gov-wb-intro">
            <p class="eyebrow">GOVERNANCE / CONSOLE</p>
            <h1 class="page-title">治理台</h1>
            <p class="page-meta">发现问题、复核证据与组织治理任务。模型提出假设，独立证据决定结论。</p>
          </div>
        </header>
        <div class="gov-home-shell" id="gov-home-shell"></div>
        <div id="gov-dialog-stream" class="gov-dialog-stream" aria-live="polite"></div>
      </div>
      ${govAuditPaneHtml()}
    </div>
  </div>`, { mode: "gov" });
  if (railOpen) setChromeState({ rail: false });
  // 对话面需要输入框；审计台由 renderMain 隐藏。
  const composerWrap = document.querySelector(".composer-wrap");
  if (composerWrap) composerWrap.hidden = false;
  paintGovDialog();
  paintGovChrome(true);
  if (govChat.paneOpen) {
    const pane = document.getElementById("gov-audit-pane");
    if (pane) pane.hidden = false;
    document.querySelector(".gov-dlg")?.classList.add("has-pane");
    paintGovAuditPane();
  }
  loadGovRecent();
  scheduleGovPoll();
}

function renderGov() {
  const badge = document.getElementById("chain-badge");
  if (badge) {
    badge.className = "chain-pill";
    badge.innerHTML = '<span class="dot"></span><span>无进行中的运行</span>';
  }
  if (govSurface === "bot") return renderGovBotDetail();
  if (govSurface === "team") return renderGovTeam();
  if (govSurface === "evolution") return renderGovEvolution();
  return renderGovDialog();
}

/* 进化台：候选 Genome 的隔离评测、硬门禁与晋级/回滚。
   页面只读服务端账本；候选补丁永远以文本渲染，不进入 DOM 执行路径。 */
let evolutionBusy = false;

function renderGovEvolution() {
  stopGovTeamPoll();
  stopGovBotDetailPoll();
  if (intake.active) closeIntake(false);
  if (settingsOpen) closeSettingsPage(false);
  if (activeSession()) detachLive();
  store.key = null;
  store.trace = null;
  renderNav();
  renderTabs();
  document.getElementById("tb-title").textContent = "进化台";
  document.getElementById("tb-chips").innerHTML = "";
  setFoot("治理台 · 进化台", "");
  renderMain('<div class="evo-page"><div id="evo-body"><div class="empty">读取进化账本…</div></div></div>', { mode: "gov" });
  if (railOpen) setChromeState({ rail: false });
  loadEvolution();
}

function paintEvolution(snapshot) {
  const host = document.getElementById("evo-body");
  if (!host || !snapshot) return;
  host.innerHTML = evolutionBodyHtml(snapshot);
}

async function loadEvolution() {
  const host = document.getElementById("evo-body");
  if (!host) return;
  try {
    const response = await fetch("/api/evolution", { cache: "no-store" });
    const data = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(data.error || `HTTP ${response.status}`);
    paintEvolution(data);
  } catch (error) {
    host.innerHTML = '<div class="empty">无法读取进化账本：' + esc(error.message) + '</div>';
  }
}

async function runEvolutionDemo() {
  if (evolutionBusy) return;
  evolutionBusy = true;
  const button = document.querySelector("[data-evo-demo]");
  const label = button ? button.textContent : "";
  if (button) { button.disabled = true; button.textContent = "评测中…"; }
  try {
    const response = await fetch("/api/evolution/demo", { method: "POST" });
    const data = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(data.error || `HTTP ${response.status}`);
    if (data.status) paintEvolution(data.status);
    else await loadEvolution();
    toast("这一代已完成：有效候选待晋级，对照候选被拒绝");
  } catch (error) {
    toast("进化评测失败：" + error.message);
  } finally {
    evolutionBusy = false;
    const next = document.querySelector("[data-evo-demo]");
    if (next) { next.disabled = false; next.textContent = label || "运行一代"; }
  }
}

async function promoteEvolution(receiptId) {
  if (evolutionBusy || !receiptId) return;
  evolutionBusy = true;
  try {
    const response = await fetch("/api/evolution/promote", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ receipt_id: receiptId }),
    });
    const data = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(data.error || `HTTP ${response.status}`);
    if (data.status) paintEvolution(data.status);
    toast("候选已晋级为实验室 active genome");
  } catch (error) {
    toast("晋级失败：" + error.message);
  } finally {
    evolutionBusy = false;
  }
}

async function rollbackEvolution() {
  if (evolutionBusy) return;
  evolutionBusy = true;
  try {
    const response = await fetch("/api/evolution/rollback", { method: "POST" });
    const data = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(data.error || `HTTP ${response.status}`);
    if (data.status) paintEvolution(data.status);
    toast("已回滚到上一代");
  } catch (error) {
    toast("回滚失败：" + error.message);
  } finally {
    evolutionBusy = false;
  }
}

function paintGovAuditTargets() {
  const host = document.getElementById("gov-audit-targets");
  if (!host) return;
  const list=document.getElementById("gov-target-results");
  govSetHtml(list,govTargetsHtml(govTargets,govWork.dir,govTargetQuery,govTargetsState));
  const note=document.getElementById("gov-target-status");
  if(note)note.textContent=govTargetsState==="error"?"目标列表更新失败，显示上次记录。":"";
  hydrateDoodles(host);
}

async function refreshGovAuditTargets() {
  try {
    const response = await fetch("/api/audit/bundles", { cache: "no-store" });
    if(!response.ok)throw new Error("targets unavailable");
    const data=await response.json();
    if(!Array.isArray(data.bundles))throw new Error("invalid target list");
    govTargetsState="ready";
    govTargets = aggregateTargets(data.bundles);
    paintGovAuditTargets();
  } catch { govTargetsState="error";paintGovAuditTargets(); }
}

function paintAuditChainBadge(chain) {
  const badge=document.getElementById("chain-badge");
  if(!badge)return;
  const state=integrityState(chain);
  badge.className="chain-pill"+(state.tone==="ok"?" ok":state.tone==="bad"?" bad":"");
  badge.innerHTML='<span class="dot"></span><span>'+esc(chain?state.text:"未加载")+
    (state.count?' · '+num(state.count)+' 事件':'')+'</span>';
}

/* 验收记录：Verdict / Integration / policy 分开显示，不折叠成 "fixed"。 */
function govAcceptanceHtml(findingId) {
  if(govAudit.acceptance===null)return '<p class="gov-scope-note">验收记录读取失败，状态未确认。</p>';
  const record = govAudit.acceptance[findingId];
  if (!record) {
    return `<div class="at-kv"><span class="k">验收记录</span><span class="v">这条 finding 还没有 DefectCase</span></div>`;
  }
  const verdict = record.verdict || "—";
  const integration = record.integration_status || "—";
  const tone = record.verified ? "ok" : record.verdict === "ACCEPT" ? "warn" : "dim";
  const reasons = (record.reason_codes || []).map(item => esc(item)).join(" · ");
  const binding = record.binding_status ? ` · binding ${esc(record.binding_status)}` : "";
  // A legacy ACCEPT without verifier evidence is history, not a current repair.
  const qualification = record.qualified === false
    ? `<em class="at-badge at-warn">未按现行策略复核 · ${esc(record.qualification || "")}</em>`
    : "";
  return `<div class="at-reg-row"><span class="at-reg-label"><span class="at-badge at-${tone}">${esc(verdict)}</span></span>
    <span class="at-reg-item">integration ${esc(integration)}${binding}${reasons ? ` · ${reasons}` : ""}</span>
    ${qualification}
  </div>
  <div class="at-kv"><span class="k">case</span><span class="v">${esc(record.case_id || "")}</span></div>
  <div class="at-kv"><span class="k">evidence</span><span class="v">${esc(String(record.evidence_digest || "").slice(0, 16))}</span></div>`;
}

function govAuditEvidenceHtml(finding) {
  const bundle = govAudit.bundle;
  if (!bundle) return "";
  return `<section class="gov-audit-evidence" id="gov-audit-evidence" aria-label="证据与签名链">
    <div class="gov-audit-evidence-head"><span>证据与链</span><span>只读 · 由宿主重算</span></div>
    ${finding ? findingEvidenceHtml(finding, govAudit.records, govWork.dir) : '<p class="gov-evidence-hint">选择一条发现，查看它的 PoC 证据、oracle 与负对照。</p>'}
    ${finding ? '<div class="at-acceptance"><div class="at-acceptance-head">独立验收</div>'+govAcceptanceHtml(finding.finding_id)+'</div>' : ""}
    <div class="gov-investigation-context"><h3>目标级证据</h3><p class="gov-scope-note">以下授权、覆盖与链记录属于整个审计包。</p></div>
    ${renderAuthorization(bundle)}
    ${renderReaEvidence(bundle, govWork.dir)}
    ${renderUncovered(bundle)}
    ${renderCoverage(bundle)}
    ${renderExternalTools(bundle)}
    ${renderChain(govAudit.chain)}
  </section>`;
}

async function fetchGovAcceptance(dir) {
  try {
    const response = await fetch(
      "/api/audit/acceptance/" + encodeURIComponent(dir), { cache: "no-store" });
    if(!response.ok)return null;
    const data=await response.json();
    return data.records&&typeof data.records==="object"&&!Array.isArray(data.records)?data.records:null;
  } catch {
    return null;
  }
}

async function loadGovAuditBundle(dir, epoch = viewGate.sequence, opts = {}) {
  const seq = ++govAudit.seq;
  govAudit.loading = true;
  govAudit.error = "";
  govWork.dir=dir;govWork.finding="";
  paintGovAuditTargets();paintGovWorkbench();paintAuditChainBadge(null);
  try {
    const bundle = await fetchGovBundle(dir);
    const refs = Array.isArray(bundle.poc_evidence_refs) ? bundle.poc_evidence_refs : [];
    const records = (await Promise.all(refs.map(async (ref) => {
      try {
        const response = await fetch(
          `/api/audit/evidence/${encodeURIComponent(dir)}/${encodeURIComponent(ref)}`,
          { cache: "no-store" },
        );
        if (!response.ok) return null;
        const doc = await response.json();
        return doc && typeof doc === "object" && doc.poc_id ? doc : null;
      } catch {
        return null;
      }
    }))).filter(Boolean);
    let chain = null;
    try {
      const response = await fetch(`/api/audit/chain/${encodeURIComponent(dir)}`, { cache: "no-store" });
      if (response.ok) chain = await response.json();
    } catch { chain = null; }
    const acceptance = await fetchGovAcceptance(dir);
    if (epoch !== viewGate.sequence || seq !== govAudit.seq) return;
    if (govAudit.dir !== dir) govWork.finding = "";
    govAudit.dir = dir;
    govAudit.bundle = bundle;
    govAudit.records = records;
    govAudit.chain = chain;
    govAudit.acceptance = acceptance;
    govAudit.loading = false;
    applyGovBundle(dir, bundle);
    govWork.dir = dir;
    const findings = Array.isArray(bundle.findings) ? bundle.findings : [];
    // 从调查分栏带过来的选中发现：只有在它确实属于这个审计包时才恢复。
    const carried = govWork.pendingFinding;
    govWork.pendingFinding = "";
    if (carried && findings.some(item => item.finding_id === carried)) {
      govWork.finding = carried;
    }
    if (govWork.finding && !findings.some(item => item.finding_id === govWork.finding)) {
      govWork.finding = "";
    }
    paintGovAuditTargets();
    paintGovWorkbench();
    paintAuditChainBadge(chain);
    if (opts.hash !== false && auditHashTarget(location.hash) !== dir) {
      history.replaceState(null, "", `#/audit/${dir}`);
    }
  } catch (error) {
    if (epoch !== viewGate.sequence || seq !== govAudit.seq) return;
    govAudit.loading = false;
    govAudit.error = "load-failed";
    govAudit.dir = "";
    govAudit.bundle = null;
    govAudit.records = [];
    govAudit.chain = null;
    govAudit.acceptance=null;
    applyGovBundle("", null);
    paintGovWorkbench();
    paintAuditChainBadge(null);
    if (auditHashTarget(location.hash)) {
      history.replaceState(null, "", "#/audit");
    }
    govWork.dir = "";
    paintGovAuditTargets();
    toast("加载审计包失败：" + error.message);
  }
}

async function renderGovAudit() {
  stopGovTeamPoll();
  stopGovBotDetailPoll();
  if (intake.active) closeIntake(false);
  if (settingsOpen) closeSettingsPage(false);
  if (activeSession()) detachLive();
  store.key = null;
  store.trace = null;
  renderNav();
  renderTabs();
  document.getElementById("tb-title").textContent = "审计台";
  document.getElementById("tb-chips").innerHTML = "";
  setFoot("治理台 · 审计台", "");
  govWork.inspector = "";
  renderMain(`<div class="gov-audit">
    <header class="gov-wb-header">
      <div class="gov-wb-intro">
        <h1 class="page-title">缺陷调查</h1>
        <p class="page-meta">审计目标 / 缺陷 / 证据 / 修复验收</p>
      </div>
      <div class="gov-wb-head-side">
        <div class="gov-target-picker">
          <button class="gov-target-current" type="button" data-gov-targets-toggle aria-expanded="false" aria-controls="gov-audit-targets">
            <span>切换目标</span><span class="gov-target-current-chev" aria-hidden="true">▾</span>
          </button>
          <div class="gov-audit-targets gov-target-popover" id="gov-audit-targets" aria-label="审计目标" hidden>
            <input class="gov-target-search" id="gov-target-search" type="search" placeholder="搜索目标…" aria-label="搜索审计目标">
            <p class="gov-scope-note" id="gov-target-status" role="status"></p>
            <div id="gov-target-results"></div>
          </div>
        </div>
        <details class="gov-new-audit-box">
          <summary>新建审计</summary>
          <form class="gov-new-audit" id="gov-new-audit">
            <label class="gov-target-field">
              <span>审计目标</span>
              <input id="gov-target-input" name="target" type="text" autocomplete="off" spellcheck="false"
                placeholder="/Applications/EvoX.app 或 /path/to/repo" aria-label="审计目标">
            </label>
            <button class="gov-wb-button strong" type="submit">开始审计</button>
          </form>
        </details>
        <button class="gov-wb-button quiet" type="button" data-gov-judgments>判断汇总</button>
      </div>
    </header>
    <div class="gov-wb-layout">
      <section class="gov-wb-list" aria-label="审计发现">
        <div id="gov-summary"></div>
        <div id="gov-findings-host"></div>
        <div id="gov-hypothesis-host"></div>
      </section>
      <div id="gov-detail-host" class="gov-wb-detail"></div>
    </div>
    <section id="gov-activity" class="gov-wb-activity" aria-label="审计作业与链验证" hidden></section>
  </div>`, { mode: "audit" });
  if (railOpen) setChromeState({ rail: false });
  const railCount = document.getElementById("rail-count");
  if (railCount) railCount.textContent = "";
  const railBody = document.getElementById("rail-body");
  if (railBody) railBody.innerHTML = '<div class="rail-empty">审计台的证据在右侧详情面板；任务详情与事件链仍可在「活动」中查看。</div>';
  const scroller = document.querySelector(".main");
  if (scroller) scroller.scrollTop = 0;
  govTargetQuery="";govTargetsState="loading";govAudit.loading=true;govAudit.error="";
  paintGovAuditTargets();
  paintGovWorkbench();
  paintGovActivity();
  const preselect = auditHashTarget(location.hash) || "";
  const epoch = viewGate.sequence;
  try {
    const r = await fetch("/api/audit/bundles", { cache: "no-store" });
    if(!r.ok)throw new Error("targets unavailable");
    const data=await r.json();
    if(!Array.isArray(data.bundles))throw new Error("invalid target list");
    if(epoch!==viewGate.sequence)return;
    govTargetsState="ready";
    govTargets=aggregateTargets(data.bundles);
    const known = govTargets.some(item => item.dir === govWork.dir);
    if (preselect) {
      // Deep links can name an older bundle of the same target; load it even
      // though the left list shows only the latest run per target.
      govWork.dir = preselect;
    } else if (!known) {
      govWork.dir = govTargets[0]?.dir || "";
    }
    paintGovAuditTargets();
    if (govWork.dir) {
      await loadGovAuditBundle(govWork.dir, epoch);
    } else {
      govAudit.loading=false;
      applyGovBundle("", null);
      paintGovWorkbench();
      paintAuditChainBadge(null);
      if (preselect) history.replaceState(null, "", "#/audit");
    }
  } catch { if(epoch===viewGate.sequence){govAudit.loading=false;govAudit.error="targets-unavailable";govTargetsState="error";paintGovAuditTargets();paintGovWorkbench();} }
  scheduleGovPoll();
}

let govPollBusy=false;
function scheduleGovPoll() {
  if(govPollTimer)return;
  govPollTimer=setInterval(async()=>{
    if(govPollBusy)return;
    const active=[...govJobs.entries()].filter(([,job])=>
      ["queued","running","pending","unknown"].includes(job.status));
    if(!active.length){clearInterval(govPollTimer);govPollTimer=null;return;}
    govPollBusy=true;
    try {
      const manual=active.filter(([,job])=>job.run_id);
      if(manual.length){
        try{
          const r=await fetch("/api/gov/runs?limit=200",{cache:"no-store"});
          if(!r.ok)throw new Error("run list unavailable");
          const data=await r.json();
          if(!Array.isArray(data.runs))throw new Error("invalid runs");
          const byId=new Map(data.runs.map(run=>[run.run_id,run]));
          for(const [,job] of manual){
            const run=byId.get(job.run_id);
            if(!run){job.poll_stale=true;continue;}
            const before=job.status;
            for(const field of ["status","audit_id","findings","evidence","error","target","source","trigger","bot_id","job_id","started_at","finished_at","triage_status","triage_mode"])
              if(Object.hasOwn(run,field))job[field]=run[field];
            job.poll_stale=false;
            if(before!=="done"&&job.status==="done"&&job.audit_id)refreshGovHistory();
          }
        }catch{for(const [,job] of manual)job.poll_stale=true;}
      }
      await Promise.all(active.filter(([,job])=>!job.run_id).map(async([id,job])=>{
        try{
          const r=await fetch("/api/audit/jobs/"+encodeURIComponent(id),{cache:"no-store"});
          if(!r.ok)throw new Error("job unavailable");
          const data=await r.json();if(!data.status)throw new Error("invalid job");
          const before=job.status;Object.assign(job,data,{poll_stale:false});
          if(before!=="done"&&job.status==="done"&&job.audit_id)refreshGovHistory();
        }catch{job.poll_stale=true;}
      }));
      if(govActive()){
        if(store.mode==="audit"){paintGovAuditTargets();paintGovWorkbench();paintGovActivity();}
        else if(govSurface==="dialog"){paintGovDialog();paintGovAuditPane();}
      }
    }finally{govPollBusy=false;}
  },2500);
}

/* options.surface: 审计台表单/重挖显式传 audit；命令与 Work 入口
   默认进对话，让操作员看到作业卡与后续响应。
   可选 flag：--target-md <path> / --osv-snapshot <path>，由服务端限制在仓库内。 */
function startGovAudit(target, options = {}) {
  const parsed = parseGovAuditArgs(target);
  const t = parsed.target;
  const raw = String(target || "").trim();
  const surface = options.surface === "workbench" || options.surface === "audit"
    ? "audit" : "dialog";
  if (!t) {
    showGovSurface(surface);
    if (surface === "dialog") {
      const ta = document.getElementById("composer-ta");
      if (ta) {
        ta.value = "/挖洞 ";
        autosize(ta);
        ta.focus();
      }
      toast("输入 /挖洞 <target>（如 /挖洞 /Applications/EvoX.app）");
    } else {
      const input = document.getElementById("gov-target-input");
      if (input) {
        const box = input.closest("details");
        if (box) box.open = true;
        input.focus();
      }
      toast("在「新建审计」里输入审计目标（如 /Applications/EvoX.app）");
    }
    return;
  }
  showGovSurface(surface);
  const slot=surface==="dialog"?beginGovResponse(`/挖洞 ${raw}`, "正在提交审计任务…"):null;
  const epoch=govDialogEpoch;
  (async () => {
    try {
      const r = await fetch("/api/gov/runs", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          target: t,
          ...(parsed.targetMd ? { target_md: parsed.targetMd } : {}),
          ...(parsed.osvSnapshot ? { osv_snapshot: parsed.osvSnapshot } : {}),
        }),
      });
      const data = await r.json().catch(() => ({}));
      if (!r.ok) throw new Error(data.error || `HTTP ${r.status}`);
      const run = data.run || {};
      const runId = String(run.run_id || "");
      if (!runId) throw new Error("服务端没有返回运行 id");
      govJobs.set(runId, {
        ...run, run_id: runId, source: run.source || "console",
        target: run.target || t, status: run.status || "unknown",
      });
      if (surface === "dialog") { if(epoch===govDialogEpoch)finishGovResponse(slot,{kind:"job",jobId:runId}); }
      else paintGovActivity();
      refreshGovHistory();
      toast("挖洞已发起 · 团队频道同步这条运行");
      scheduleGovPoll();
    } catch (error) {
      if (surface === "dialog" && epoch===govDialogEpoch) {
        finishGovResponse(slot,{ kind: "card", html: govDialogErrorHtml("挖洞发起失败：" + error.message) });
      }
      toast("挖洞发起失败：" + error.message);
    }
  })();
}

/* G2 发现处置:change 事件文档级委托(卡流重绘频繁,逐卡绑定会被拆掉)。
   POST 落盘+落链;失败回滚 select 并报原因——处置是操作员决定,
   必须给出可见结果(与审计台的处置语义逐条一致)。 */
document.addEventListener("change", event => {
  const select = event.target.closest(".gov-disp");
  if (!select) return;
  const dir = select.dataset.dir;
  const fid = select.dataset.finding;
  const disposition = select.value;
  if (!dir || !fid) return;
  (async () => {
    const status = select.parentElement?.querySelector(".gov-disp-status");
    if (status) status.textContent = "记录中…";
    select.disabled=true;
    try {
      const r = await fetch(
        `/api/audit/disposition/${encodeURIComponent(dir)}/${encodeURIComponent(fid)}`,
        { method: "POST", headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ disposition }) });
      const data = await r.json().catch(() => ({}));
      if (!r.ok) throw new Error(data.error || `HTTP ${r.status}`);
      // 内存投影同步:重绘/轮询后下拉仍显示操作员的选择
      const meta = govFindings.get(dir);
      const finding = meta && meta.findings.find(f => f.finding_id === fid);
      if (finding) finding.operator_disposition = disposition || null;
      if (govActive()&&govWork.dir===dir)paintGovWorkbench();
      if (status) status.textContent = "已记录";
      toast(`已记录 · ${fid} → ${disposition ? "已落链" : "已清除"}`);
    } catch (error) {
      // 回滚到投影中的当前值
      const meta = govFindings.get(dir);
      const finding = meta && meta.findings.find(f => f.finding_id === fid);
      select.value = (finding && finding.operator_disposition) || "";
      if (status) status.textContent = `记录失败：${error.message}`;
      toast("处置失败：" + error.message);
    } finally {select.disabled=false;}
  })();
});

/* 审计台发现表:只看未处置（checkbox change）与搜索框 input。
   搜索只重绘结果表——整块重绘会丢焦点/光标。 */
document.addEventListener("change", event => {
  const toggle = event.target.closest("[data-gov-unhandled]");
  if (!toggle || !govActive()) return;
  govWork.unhandled = !!toggle.checked;
  paintGovWorkbench();
});

document.addEventListener("input", event => {
  if(event.target.id==="gov-target-search"){govTargetQuery=event.target.value;paintGovAuditTargets();return;}
  const search = event.target.closest("[data-gov-search]");
  if (!search || !govActive()) return;
  govWork.query = search.value;
  paintGovFindingsResults();
});

document.addEventListener("submit", event => {
  if (event.target.closest("#gov-bot-intent")) {
    event.preventDefault();
    const input = document.getElementById("gov-bot-intent-input");
    startGovIntent(input ? input.value : "");
    return;
  }
  if (event.target.closest("#gov-bot-dispatch")) {
    event.preventDefault();
    startGovBotRun();
    return;
  }
  if (event.target.closest("#gov-routine-form")) {
    event.preventDefault();
    startGovRoutine();
    return;
  }
  if (event.target.closest("#gov-swarm-form")) {
    event.preventDefault();
    startGovSwarm();
    return;
  }
  if (event.target.closest("#gov-bot-settings-form")) {
    event.preventDefault();
    saveGovBotSettings();
    return;
  }
  const form = event.target.closest("#gov-new-audit");
  if (!form) return;
  event.preventDefault();
  const input = document.getElementById("gov-target-input");
  startGovAudit(input ? input.value : "", { surface: "audit" });
});

document.addEventListener("change", event => {
  if (event.target.closest("#gov-bot-select")) {
    syncGovBotDispatch();
    return;
  }
  const routineBot = event.target.closest("#gov-routine-bot");
  if (routineBot) {
    govRoutineSelected = routineBot.value;
    const host = document.getElementById("gov-routine-form-host");
    if (host) host.dataset.govSig = govTeam.bots.map(bot => bot.id).join(",") + "|" + govRoutineSelected;
    return;
  }
  const routineToggle = event.target.closest("[data-gov-routine-toggle]");
  if (routineToggle) {
    setGovRoutineEnabled(routineToggle.dataset.govRoutineToggle, routineToggle.checked, routineToggle);
  }
});

/* ================================================================ Chat
   对话是“回答”，不是“运行”：每次回答仍是一笔受预算约束、进事件链的
   模型调用，但不执行工具。需要执行时，用户点「转为委托」。 */

const {
  adoptDefaultChatModel, loadChatModels, renderChatModelMenu, syncChatConfig,
  renderChatConfig, saveChatConfig, clearChatConfigKey, setDefaultChatModel,
  addChatConfigProvider, deleteChatConfigProvider,
  setAddChatKind, applyChatPreset, setCardChatKind,
  testChatConfig, deleteVisionConfig,
  selectChatConfigProvider, openAddChatConfig, closeAddChatConfig, refreshChatConfig,
  toggleChatModelEffort, pickChatModelEffort, closeChatModelEffort,
} = createChatConfig({
  esc, num, chat, chatModelChoice, saveChatModelChoice, paintModelBadge, toast,
  adoptDefaultWorkModel,
  getHealth: () => health,
  getChatModels: () => chatModels,
  setChatModels: value => { chatModels = value; },
  getChatConfig: () => chatConfig,
  setChatConfig: value => { chatConfig = value; },
  getChatConfigSource: () => chatConfigSource,
  setChatConfigSource: value => { chatConfigSource = value; },
  getChatModelTouched: () => chatModelTouched,
  getWorkModelChoice: () => modelChoice,
});


/* 判断记录与定时任务两个 surface（viewer/app/pages.js）。
   数据一个来自 API、一个来自 localStorage；渲染原语仍由本文件提供。 */
const {
  renderReviews, renderScheduledPage,
} = createPages({
  renderMain, setFoot, toast,
  getViewGateSequence: () => viewGate.sequence,
  getScenarios: () => SCENARIOS,
  getModelCatalog: () => modelCatalog,
  getSharedModelDefault: () => sharedModelDefault,
  effortLevels: () => EFFORT_LEVELS,
  effortLabel: key => EFFORT_LABEL[key] || key || "",
  fetchImpl: (...args) => fetch(...args),
});

const { renderMarketplace } = createMarketplace({
  renderMain, setFoot, toast, hydrateDoodles,
  getViewGateSequence: () => viewGate.sequence,
  fetchImpl: (...args) => fetch(...args),
});

/* 侧栏渲染与外壳交互已抽成独立模块（viewer/app/sidebar.js）。运行行/项目段
   仍在本文件，由 renderNav 通过 deps 编排；置顶状态也留在本文件（chat-ui 需读）。 */
const {
  renderNav, renderSidebarNav, paintNavActive, refreshGovHistory,
  renderPinned, renderQuickStart, markQuickStart, dismissQuickStart,
  paintSections, toggleSection, mountShell: mountSidebarShell,
  paintGovSurfaceNav,
  renderRuns, renderProjects, addProject, createProject, assignRunProject,
  beginProjectCreate, beginProjectEdit, cancelProjectForm, toggleProject, getProject,
  getProjects, getRunProject, getProjectFilter, setProjectFilter, setOlderOpen, setRunFilter, hiddenSections,
} = createSidebar({
  getGovSurface: () => govSurface,
  renderChats: (...args) => renderChats(...args),
  getRunHistory: () => runHistory,
  getProjects: () => projects,
  onAssignProject: (runId, projectId) => assignRunProjectApi(runId, projectId),
  getChatThreads: () => chatThreads,
  getModelCatalog: () => modelCatalog,
  getLedgerOpen: () => ledgerOpen,
  getActiveKey: () => store.key,
  isChatPinned,
  stateClass,
  hydrateDoodles,
  doodleSvg,
  tplTitle,
  runLabel,
});

const {
  loadChatThreads, renderChats, handleChatDelete, leaveChat, paintChatChrome, renderChatHead,
  rememberChatMemory, refreshChatMemory, deleteChatMemory,
  detachChatChrome, switchToChat, newChat, openChat, renderChat,
  renderChatAttachChips, handleChatFiles, paintSendState, restoreSendButton, setChatStreaming,
  stopChat, decideChatTool, sendChatFromComposer, streamChat, beginChatEdit, cancelChatEdit, saveChatEdit,
  regenerateChat, copyChatMessage, delegateChatMessage,
} = createChatUI({
  chat, chatModelChoice, esc, chatSectionHtml, chatRowsHtml, isChatPinned, toast, intake,
  store, activeSession, detachLive, setChromeState, closeIntake, closeSettingsPage,
  renderNav, renderMain, stageEmptyHtml, autosize, paintSections, selectRun,
  prepareCardRuns: (...args) => prepareCardRuns(...args),
  aiAvatarHtml, chatMessageHtml,
  withRunStatus: (...args) => withRunStatus(...args),
  chatCardHtml: (...args) => chatCardHtml(...args),
  nearMainBottom, scrollMainBottom, hydrateDoodles, parseSseFrame, renderMarkdown,
  copyText, startIntake, adoptDefaultChatModel, loadChatModels,
  paintCtxRing, renderApprovalMenu,
  getChatModels: () => chatModels,
  getApprovalMode: () => approvalMode,
  getHealth: () => health,
  getChatThreads: () => chatThreads,
  setChatThreads: value => { chatThreads = value; },
  getChatConfig: () => chatConfig,
  getSettingsOpen: () => settingsOpen,
  setLedgerOpen: value => { ledgerOpen = value; },
  retainPreview: () => previewRetainRun(null),
  getViewEpoch: () => viewGate.sequence,
  invalidateView: () => viewGate.invalidate(),
});

/* ------------------------------------------- 对话内执行卡（chat v2 · P1）
   对话本身绝不执行工具：模型只能在回答里提出一个提案块，前端把它渲染成一张
   卡片；只有用户点「开始执行」，卡片才把提案（含用户的编辑）交给确认端点，
   由运行流水线创建一次受治理的运行。卡片之后的进度不是前端猜的——它订阅运行
   自己的 SSE，与 Work 视图读同一份签名轨迹。 */

const {
  chatCardHtml, cardState, readCardDraft, paintCard, startCardRun, dismissCard, reconsiderCard,
  withRunStatus, prepareCardRuns, decideFromCard, stopFromCard, openRunFromCard,
} = createChatRuns({
  esc, actionCardHtml, runMirrorHtml, mirrorFrom, stripTags, describe, chat, modelChoice,
  getApprovalMode: () => approvalMode,
  getRunHistory: () => runHistory,
  modelSupportsEffort: key => {
    const entry = modelCatalog.find(model => model.key === key);
    return !!(entry && entry.supportsEffort);
  },
  renderChat, loadChatThreads, toast, applyDelta, openLive,
});

let addMenuWorkspaceOpen = false;
let addMenuError = "";

function bindChatAttachments() {
  const files = document.getElementById("chat-files");
  if (files) files.addEventListener("change", handleChatFiles);
}

/* “+”菜单在舞台态会从屏幕中部的 composer 展开：固定向上会在短视口
   越出顶栏。按实际可用空间选择方向并限制高度，菜单内部滚动。 */
function placeAddMenu() {
  const menu = document.getElementById("composer-add-menu");
  const box = document.getElementById("composer-box");
  if (!menu || !box || menu.hidden) return;
  const topbar = document.querySelector(".topbar");
  const ceiling = topbar ? topbar.getBoundingClientRect().bottom + 8 : 8;
  menu.style.top = "";
  menu.style.bottom = "";
  menu.style.maxHeight = "";
  const m = menu.getBoundingClientRect();
  const b = box.getBoundingClientRect();
  const above = Math.max(0, b.top - 8 - ceiling);
  const below = Math.max(0, window.innerHeight - b.bottom - 8 - 12);
  if (above >= Math.min(240, below) || above >= below) {
    menu.style.bottom = "calc(100% + 8px)";
    menu.style.top = "auto";
    menu.style.maxHeight = `${Math.min(460, above)}px`;
  } else {
    menu.style.top = "calc(100% + 8px)";
    menu.style.bottom = "auto";
    menu.style.maxHeight = `${Math.min(460, below)}px`;
  }
}

function renderAddMenu() {
  const menu = document.getElementById("composer-add-menu");
  const plus = document.getElementById("composer-open");
  if (!menu) return;
  if (chat.active) {
    menu.innerHTML = composerAddMenuHtml({
      attachmentCount: chat.attachments.length,
      workspaceOpen: addMenuWorkspaceOpen,
      error: addMenuError,
    });
  } else {
    const general = isGeneralTemplate();
    const limits = effectiveDraftBudget();
    const budget = attach.budget || {
      maxCalls: limits.max_calls || 0,
      maxCostMicrousd: limits.max_cost_microusd || 0,
    };
    const template = (templates.find(t => t.key === tplKey) || {}).title || tplKey;
    menu.innerHTML = workAddMenuHtml({
      general,
      sourceCount: attach.sources.length,
      scopeCount: attach.scope.size,
      project: attach.project.path.trim().split("/").pop() || "",
      toolCount: attach.tools.length,
      template: String(template).split("：")[0],
      budget: `${Number(budget.maxCalls || 0)} calls · ${num(budget.maxCostMicrousd || 0)} µ`,
      fast: fastMode,
      computer: computerUseMode,
      vision: visionMode,
    });
  }
  menu.hidden = false;
  placeAddMenu();
  plus?.classList.add("open");
  plus?.setAttribute("aria-expanded", "true");
  plus?.setAttribute("title", "收起添加内容");
}

function closeAddMenu() {
  const menu = document.getElementById("composer-add-menu");
  const plus = document.getElementById("composer-open");
  if (menu) menu.hidden = true;
  addMenuWorkspaceOpen = false;
  addMenuError = "";
  plus?.classList.remove("open");
  plus?.setAttribute("aria-expanded", "false");
  plus?.setAttribute("title", "添加内容");
}

function openWorkAddDetail(group) {
  closeAddMenu();
  attach.open = true;
  attach.fromMenu = true;
  attach.openGroup = group;
  renderAttachPanel();
  refreshAttachData();
  document.getElementById("attach-panel")?.querySelector("[data-attach-back]")?.focus();
}

function closeAttachDetail(openMenu = false) {
  attach.open = false;
  attach.fromMenu = false;
  renderAttachPanel();
  if (openMenu) renderAddMenu();
}

function toggleAddMenu() {
  const menu = document.getElementById("composer-add-menu");
  if (menu && !menu.hidden) {
    closeAddMenu();
    return;
  }
  if (attach.open) {
    attach.open = false;
    attach.fromMenu = false;
    renderAttachPanel();
  }
  addMenuWorkspaceOpen = false;
  addMenuError = "";
  renderAddMenu();
  if (!chat.active) {
    refreshAttachData().then(() => {
      const live = document.getElementById("composer-add-menu");
      // 异步重绘若落在指针交互（按下~抬起）之间会吞掉整次点击：挂起到 mouseup 后补发
      if (live && !live.hidden && !chat.active) {
        if (window.__pointerBusy?.()) window.__markPendingChromeRepaint?.();
        else renderAddMenu();
      }
    });
  }
}

async function attachWorkspaceFile(path) {
  const relative = String(path || "").trim();
  if (!relative) {
    addMenuError = "请输入工作区相对路径";
    renderAddMenu();
    return;
  }
  if (chat.attachments.length >= 3) {
    addMenuError = "最多 3 个附件";
    renderAddMenu();
    return;
  }
  const owner = chat.current;
  const thread = owner?.id ? "&threadId=" + encodeURIComponent(owner.id) : "";
  try {
    const response = await fetch(`/api/chat/workspace-file?path=${encodeURIComponent(relative)}${thread}`);
    const data = await response.json().catch(() => ({}));
    if (chat.current !== owner || !chat.active) return;
    if (!response.ok || typeof data.text !== "string") {
      addMenuError = data.error || "读取失败";
      renderAddMenu();
      return;
    }
    if (chat.attachments.some(item => item.name === data.name && item.text === data.text)) {
      addMenuError = "这个文件已经添加";
      renderAddMenu();
      return;
    }
    chat.attachments.push({ name: data.name, text: data.text });
    renderChatAttachChips();
    paintSendState();
    closeAddMenu();
  } catch {
    addMenuError = "读取失败";
    renderAddMenu();
  }
}

/* Work composer 的 `@`：只插入相对路径，不把文件内容折进任务。
   文件检索走只读 API；键盘选择优先于提交/历史。 */
const workspaceMention = {
  open: false, start: 0, end: 0, query: "", files: [], index: 0,
  loading: false, error: "", timer: 0, token: 0,
};

function closeWorkspaceMention() {
  clearTimeout(workspaceMention.timer);
  workspaceMention.open = false;
  workspaceMention.files = [];
  workspaceMention.index = 0;
  workspaceMention.loading = false;
  workspaceMention.error = "";
  const menu = document.getElementById("workspace-mention-menu");
  if (menu) menu.hidden = true;
}

function paintWorkspaceMention() {
  const menu = document.getElementById("workspace-mention-menu");
  if (!menu || !workspaceMention.open) return;
  menu.innerHTML = workspaceMentionHtml({
    files: workspaceMention.files,
    query: workspaceMention.query,
    index: workspaceMention.index,
    loading: workspaceMention.loading,
    error: workspaceMention.error,
  });
  menu.hidden = false;
  menu.querySelector(".mention-item.active")?.scrollIntoView({ block: "nearest" });
}

function fetchWorkspaceMention() {
  const token = ++workspaceMention.token;
  workspaceMention.loading = true;
  workspaceMention.error = "";
  paintWorkspaceMention();
  const query = encodeURIComponent(workspaceMention.query);
  fetch(`/api/chat/workspace-files?q=${query}&limit=12`, { cache: "no-store" })
    .then(async response => {
      const data = await response.json().catch(() => ({}));
      if (token !== workspaceMention.token || !workspaceMention.open) return;
      if (!response.ok) throw new Error(data.error || "读取失败");
      workspaceMention.files = Array.isArray(data.files) ? data.files : [];
      workspaceMention.loading = false;
      workspaceMention.index = 0;
      paintWorkspaceMention();
    })
    .catch(error => {
      if (token !== workspaceMention.token || !workspaceMention.open) return;
      workspaceMention.loading = false;
      workspaceMention.error = error.message || "读取失败";
      paintWorkspaceMention();
    });
}

function updateWorkspaceMention() {
  const ta = document.getElementById("composer-ta");
  if (!ta || chat.active || ta.selectionStart !== ta.selectionEnd) {
    closeWorkspaceMention();
    return;
  }
  const found = mentionQueryAt(ta.value, ta.selectionStart);
  if (!found) {
    closeWorkspaceMention();
    return;
  }
  const changed = !workspaceMention.open || found.query !== workspaceMention.query;
  workspaceMention.open = true;
  workspaceMention.start = found.start;
  workspaceMention.end = found.end;
  workspaceMention.query = found.query;
  if (changed) {
    clearTimeout(workspaceMention.timer);
    workspaceMention.files = [];
    workspaceMention.index = 0;
    workspaceMention.error = "";
    workspaceMention.loading = true;
    workspaceMention.timer = setTimeout(fetchWorkspaceMention, 120);
  }
  paintWorkspaceMention();
  if (!document.getElementById("composer-add-menu")?.hidden) closeAddMenu();
}

function selectWorkspaceMention(path) {
  const ta = document.getElementById("composer-ta");
  if (!ta) return;
  const result = insertWorkspaceMention(
    ta.value, workspaceMention.start, workspaceMention.end, path,
  );
  closeWorkspaceMention();
  ta.value = result.text;
  ta.focus();
  ta.setSelectionRange(result.caret, result.caret);
  autosize(ta);
  ta.dispatchEvent(new Event("input", { bubbles: true }));
}

function workspaceMentionKey(event) {
  if (!workspaceMention.open) return false;
  if (event.isComposing || event.keyCode === 229) return false;
  const files = workspaceMention.files;
  if (event.key === "ArrowDown" || event.key === "ArrowUp") {
    if (!files.length) return false;
    event.preventDefault();
    const delta = event.key === "ArrowDown" ? 1 : -1;
    workspaceMention.index = (workspaceMention.index + delta + files.length) % files.length;
    paintWorkspaceMention();
    return true;
  }
  if (event.key === "Enter" || event.key === "Tab") {
    const file = files[workspaceMention.index];
    if (!file) return false;
    event.preventDefault();
    selectWorkspaceMention(file.path);
    return true;
  }
  if (event.key === "Escape") {
    event.preventDefault();
    event.stopPropagation();
    closeWorkspaceMention();
    return true;
  }
  return false;
}

function bindComposerAddMenu() {
  const menu = document.getElementById("composer-add-menu");
  if (!menu) return;
  menu.addEventListener("click", event => {
    const workRow = event.target.closest("[data-work-add]");
    if (workRow) {
      event.stopPropagation();
      if (workRow.disabled) return;
      const view = workRow.dataset.workAdd;
      openWorkAddDetail(view === "settings" ? "tpl" : view);
      return;
    }
    const row = event.target.closest("[data-add-action]");
    if (!row) return;
    event.stopPropagation();
    if (row.disabled) return;
    const action = row.dataset.addAction;
    if (action === "files") {
      closeAddMenu();
      document.getElementById("chat-files")?.click();
      return;
    }
    if (action === "workspace") {
      addMenuWorkspaceOpen = true;
      addMenuError = "";
      renderAddMenu();
      menu.querySelector("[data-add-workspace-input]")?.focus();
    }
  });
  menu.addEventListener("submit", event => {
    if (!event.target.closest("[data-add-workspace-form]")) return;
    event.preventDefault();
    const input = menu.querySelector("[data-add-workspace-input]");
    attachWorkspaceFile(input ? input.value : "");
  });
  menu.addEventListener("keydown", event => {
    if (event.key !== "Escape") return;
    event.stopPropagation();
    closeAddMenu();
    document.getElementById("composer-open")?.focus();
  });
}

/* 模型大卡片必须是 viewport 级浮层：舞台的 .moonshot-stage 有 transform，
   会把 fixed 菜单变成相对舞台定位，还会被 .main 的 overflow 裁掉。
   移到 body 后，placeModelMenu 的 fixed 坐标才真正相对视口。 */
function portalComposerMenus() {
  for (const id of ["chat-model-menu", "work-model-menu"]) {
    const menu = document.getElementById(id);
    if (menu && menu.parentElement !== document.body) document.body.appendChild(menu);
  }
}

function bind() {
  hydrateDoodles();
  applyMotion();
  portalComposerMenus();
  bindSettings();
  bindChatAttachments();
  bindComposerAddMenu();
  bindComposer();
  bindGlobalActions();
  bindNavigation();
  bindEvidence();
  bindMainInteractions();
  document.addEventListener("click", handleProjectControls);
  document.addEventListener("error", event => {
    const media = event.target;
    if (!media || !["VIDEO", "AUDIO"].includes(media.tagName || "")) return;
    const figure = typeof media.closest === "function" ? media.closest(".run-card-media") : null;
    if (figure) figure.classList.add("media-failed");
  }, true);
  bindShell();
  mountZkShell({
    getProjects: () => getProjects(),
    getBoundProject: () => attach.project,
    bindProjectContext: project => bindProjectContext(project),
    clearProjectContext: () => clearProjectContext(),
    setRunFilter: query => setRunFilter(query),
    hiddenSections: () => hiddenSections(),
    toast: message => toast(message),
  });
  zkComposer = mountZkComposer({
    esc,
    toast: message => toast(message),
    autosize: el => autosize(el),
    hydrateDoodles: root => hydrateDoodles(root),
    composerSubmit: () => composerSubmit(),
    paintGovInput: () => paintGovInput(),
    paintChatSend: () => paintSendState(),
    getHealth: () => health,
    getRuntime: () => {
      const s = activeSession();
      const messages = chat.current && Array.isArray(chat.current.messages) ? chat.current.messages : [];
      let lastUserText = "";
      for (let i = messages.length - 1; i >= 0; i--) {
        if (messages[i] && messages[i].role === "user") { lastUserText = String(messages[i].text || ""); break; }
      }
      return {
        chatActive: !!chat.active,
        chatThreadId: chat.current && chat.current.id ? String(chat.current.id) : "",
        chatStreaming: !!chat.streaming,
        chatLastUserText: lastUserText,
        govStreaming: !!govChat.streaming,
        sessionRunning: !!(s && s.running && !s.finished),
        sessionStopRequested: !!(s && (s.stopRequested || s.stopping)),
      };
    },
    isGovActive: () => govComposerActive(),
    isIntakeActive: () => !!intake.active,
    getDraftScope: () => {
      if (govComposerActive()) return { key: `gov:${(govChat.thread && govChat.thread.id) || "new"}` };
      if (chat.active) return { key: `chat:${(chat.current && chat.current.id) || "new"}` };
      const s = activeSession();
      const main = document.getElementById("main");
      const view = (main && main.dataset.view) || "";
      if (s && !intake.active && (s.running || view === "run")) return { key: `run:${s.id}` };
      return { key: "work:home" };
    },
    getIdlePlaceholder: () => {
      if (govComposerActive()) return GOV_PLACEHOLDER;
      if (chat.active) return "给 FCode 发消息…";
      const main = document.getElementById("main");
      const view = (main && main.dataset.view) || "";
      if (view === "empty" || intake.active) {
        return attach.project.projectId
          ? `在「${attach.project.name || "项目"}」中要完成什么？`
          : "描述你想完成的任务…";
      }
      return attach.project.projectId
        ? `在「${attach.project.name || "项目"}」中继续要做什么？`
        : "给 FCode 发消息…";
    },
    getPromptHistory: () => promptHistory,
    pushHistory: text => pushHistory(text),
    isSlashMenuOpen: () => {
      const el = document.getElementById("slash-menu");
      return !!(el && !el.hidden);
    },
    stopChat: () => stopChat(),
    stopRun: () => stopRun(),
    sendChatFromComposer: () => sendChatFromComposer(),
    sendOperatorFollowUp: delivery => sendOperatorMessage(delivery),
    isChatStreamActive: () => !!chat.streaming,
    getChatAttachments: () => chat.attachments || [],
    setChatAttachments: list => { chat.attachments = Array.isArray(list) ? list.slice() : []; },
    getChatAttachmentCount: () => (chat.attachments ? chat.attachments.length : 0),
    renderChatAttachments: () => renderChatAttachChips(),
    onWorkQueueAction: button => handleQueueAction(button),
    reorderWorkQueueToId: (draggedId, targetId, after, computeIndex) => {
      const s = activeSession();
      if (!s || !Array.isArray(s.queuedMsgs)) return;
      const dragged = s.queuedMsgs.find(m => String(m.id) === String(draggedId));
      if (!dragged) return;
      const toIndex = computeIndex(s.queuedMsgs, draggedId, targetId, after);
      if (Number.isInteger(toIndex)) reorderQueuedTo(s, dragged, toIndex);
    },
    getActiveWorkSession: () => activeSession(),
    getPlanProgress: () => {
      // 与 app/task-thread.js 的 lastPlan 同源：trace 没有顶层 plan，计划在 rounds[].plan / plan_after。
      const trace = shownTrace() || (activeSession() && activeSession().trace) || null;
      const rounds = trace ? (trace.rounds || []) : [];
      let plan = null;
      for (let i = rounds.length - 1; i >= 0; i--) {
        if (rounds[i] && rounds[i].plan_after) { plan = rounds[i].plan_after; break; }
        if (rounds[i] && rounds[i].plan) { plan = rounds[i].plan; break; }
      }
      const todos = plan && Array.isArray(plan.todos) ? plan.todos : null;
      if (!todos || !todos.length) return null;
      return { done: todos.filter(todo => todo && todo.status === "done").length, total: todos.length };
    },
    getContextUsage: () => {
      if (govActive()) return null;
      let budget = null;
      if (chat.active && chat.current && chat.current.budget) {
        const cb = chat.current.budget;
        if (cb.tokens_used !== undefined && cb.limits && cb.limits.max_tokens) budget = cb;
      }
      if (!budget) {
        const trace = shownTrace() || (activeSession() && activeSession().trace) || null;
        const rounds = trace ? (trace.rounds || []) : [];
        for (let i = rounds.length - 1; i >= 0; i--) {
          const b = rounds[i].budget_after || {};
          if (b.tokens_used !== undefined && b.limits && b.limits.max_tokens) { budget = b; break; }
        }
      }
      if (!budget) return null;
      const used = budget.tokens_used || 0;
      const max = budget.limits.max_tokens || 1;
      return { used, max, pct: Math.min(100, Math.round((used / max) * 100)) };
    },
  });
  // 上下文容量圆圈:每 3s 从 runHistory 取最新 budget 数据刷新
  setInterval(paintCtxRing, 3000);
  paintCtxRing();
}

function bindComposer() {
  document.getElementById("pick").addEventListener("change", event => {
    if (event.target.files[0]) fromFile(event.target.files[0]);
  });
  const ta = document.getElementById("composer-ta");
  document.addEventListener("pointerdown",event=>{
    if(!event.target.closest("#gov-command-menu,#composer-ta"))closeGovPicker();
  });
  ta.addEventListener("input", () => {
    if(govComposerActive()){autosize(ta);closeGovPicker();paintGovInput();return;}
    updateWorkspaceMention();
    autosize(ta);
    updateSlashMenu();
    if (chat.active) { paintSendState(); if (zkComposer) zkComposer.onInput(); return; }
    if (zkComposer) { zkComposer.onInput(); return; }
    const s = activeSession();
    if (!(s && s.running && !s.finished)) {
      document.getElementById("send").disabled = !(health && health.live);
    }
  });
  ta.addEventListener("keydown", event => {
    if(govComposerActive()){
      if(event.isComposing || event.keyCode===229)return;
      const menu=document.getElementById("gov-command-menu");
      if(menu && !menu.hidden){
        if(event.key==="Escape"){event.preventDefault();closeGovPicker();return;}
        if(["ArrowDown","ArrowUp"].includes(event.key)){
          event.preventDefault();govInput.index=Math.max(0,Math.min(govInput.items.length-1,govInput.index+(event.key==="ArrowDown"?1:-1)));renderGovPicker();return;
        }
        if((event.key==="Enter"&&!event.shiftKey)||event.key==="Tab"){
          event.preventDefault();chooseGovCommand(govInput.items[govInput.index]?.cmd);return;
        }
      }
      if(event.key==="Enter"&&!event.shiftKey){event.preventDefault();composerSubmit();return;}
      if(event.key==="ArrowUp"&&ta.selectionStart===0&&govInput.history.length){
        event.preventDefault();
        if(govInput.historyIndex===-1){govInput.before=ta.value;govInput.historyIndex=govInput.history.length-1;}
        else govInput.historyIndex=Math.max(0,govInput.historyIndex-1);
        ta.value=govInput.history[govInput.historyIndex];autosize(ta);paintGovInput();return;
      }
      if(event.key==="ArrowDown"&&govInput.historyIndex!==-1){
        event.preventDefault();govInput.historyIndex++;
        if(govInput.historyIndex>=govInput.history.length){govInput.historyIndex=-1;ta.value=govInput.before;}
        else ta.value=govInput.history[govInput.historyIndex];
        autosize(ta);paintGovInput();return;
      }
      return;
    }
    // `@` 选择器优先于提交/历史：菜单开着时 ↑↓/Enter/Esc 属于它。
    if (workspaceMentionKey(event)) return;
    // 判定在 core/keyboard.js（Node 可测）：IME 守卫 → 斜杠菜单 → 提交/历史。
    // 这里只执行效果；行为与内联实现逐条一致（含 preventDefault 的时机）。
    const menu = document.getElementById("slash-menu");
    if (zkComposer && zkComposer.handleKeyDown(event)) return;
    const action = composerKeyAction(event, {
      slashMenuOpen: !!(menu && !menu.hidden),
      caretAtStart: ta.selectionStart === 0,
      hasHistory: promptHistory.length > 0,
      historyActive: historyIndex !== -1,
    });
    if (action === "ime") return;
    if (action === "slash-down") { event.preventDefault(); slashIndex = Math.min(slashItems.length - 1, slashIndex + 1); updateSlashMenu(); return; }
    if (action === "slash-up") { event.preventDefault(); slashIndex = Math.max(0, slashIndex - 1); updateSlashMenu(); return; }
    if (action === "slash-tab") {
      event.preventDefault();
      const command = slashItems[slashIndex];
      if (command) { ta.value = command.cmd + " "; autosize(ta); updateSlashMenu(); }
      return;
    }
    if (action === "slash-run") {
      event.preventDefault();
      const command = slashItems[slashIndex];
      if (command) runSlash(command.cmd.slice(1));
      return;
    }
    if (action === "slash-close") { event.preventDefault(); menu.hidden = true; return; }
    if (action === "submit") {
      event.preventDefault();
      pushHistory(ta.value.trim());
      composerSubmit();
      return;
    }
    if (action === "history-prev") {
      event.preventDefault();
      if (historyIndex === -1) {
        draftBeforeHistory = ta.value;
        historyIndex = promptHistory.length - 1;
      } else {
        historyIndex = Math.max(0, historyIndex - 1);
      }
      ta.value = promptHistory[historyIndex];
      autosize(ta);
      return;
    }
    if (action === "history-next") {
      event.preventDefault();
      if (historyIndex < promptHistory.length - 1) {
        historyIndex += 1;
        ta.value = promptHistory[historyIndex];
      } else {
        historyIndex = -1;
        ta.value = draftBeforeHistory;
      }
      autosize(ta);
    }
  });
  document.getElementById("workspace-mention-menu")?.addEventListener("click", event => {
    const row = event.target.closest("[data-mention-path]");
    if (!row) return;
    event.stopPropagation();
    selectWorkspaceMention(row.dataset.mentionPath);
  });
  const apvBtn = document.getElementById("approval-btn");
  const apvMenu = document.getElementById("approval-menu");
  const modelBtn = document.getElementById("model-btn");
  const chatModelMenu = document.getElementById("chat-model-menu");
  const workModelMenu = document.getElementById("work-model-menu");
  const effortToggleSelector = "[data-chatmodel-effort-toggle]";
  const closeModelMenus = () => {
    chatModelMenu.hidden = true;
    workModelMenu.hidden = true;
    closeChatModelEffort();
  };
  const syncModelMenuAria = () => {
    const open = [chatModelMenu, workModelMenu].find(menu => !menu.hidden);
    modelBtn.setAttribute("aria-expanded", String(!!open));
    modelBtn.setAttribute("aria-controls", (open || ((chat.active || govComposerActive()) ? chatModelMenu : workModelMenu)).id);
  };
  // Existing close paths own the state; reflect them instead of adding another menu state.
  const modelMenuObserver = new MutationObserver(() => {
    if (chatModelMenu.hidden) closeChatModelEffort();
    syncModelMenuAria();
  });
  for (const menu of [chatModelMenu, workModelMenu]) {
    modelMenuObserver.observe(menu, { attributes: true, attributeFilter: ["hidden"] });
    menu.addEventListener("keydown", event => {
      if (event.isComposing || event.keyCode === 229) return;
      const items = [...menu.querySelectorAll("button:not(:disabled)")].filter(el => el.getClientRects().length);
      if (!items.length) return;
      const i = items.indexOf(document.activeElement);
      let next;
      if (event.key === "ArrowDown") next = (i + 1) % items.length;
      else if (event.key === "ArrowUp") next = (i < 0 ? items.length - 1 : (i - 1 + items.length) % items.length);
      else if (event.key === "Home") next = 0;
      else if (event.key === "End") next = items.length - 1;
      else if (event.key === "Escape") {
        event.preventDefault();
        event.stopPropagation();
        if (menu === chatModelMenu && menu.querySelector(`${effortToggleSelector}[aria-expanded="true"]`)) {
          toggleChatModelEffort();
          menu.querySelector(effortToggleSelector)?.focus({ preventScroll: true });
        } else {
          closeModelMenus();
          modelBtn.focus({ preventScroll: true });
        }
        return;
      } else return;
      event.preventDefault(); items[next].focus();
    });
  }
  syncModelMenuAria();
  apvBtn.addEventListener("click", event => {
    event.stopPropagation();
    closeModelMenus();
    apvMenu.hidden = !apvMenu.hidden;
    apvBtn.setAttribute("aria-expanded", apvMenu.hidden ? "false" : "true");
    if (!apvMenu.hidden) {
      placeApprovalMenu();
      apvMenu.querySelector('[aria-checked="true"]')?.focus({ preventScroll: true });
    }
  });
  apvMenu.addEventListener("keydown", event => {
    const items = [...apvMenu.querySelectorAll("[data-approval-mode]")];
    const index = items.indexOf(document.activeElement);
    let next = -1;
    if (event.key === "ArrowDown") next = (index + 1 + items.length) % items.length;
    if (event.key === "ArrowUp") next = (index - 1 + items.length) % items.length;
    if (event.key === "Home") next = 0;
    if (event.key === "End") next = items.length - 1;
    if (next >= 0 && items[next]) {
      event.preventDefault();
      items[next].focus({ preventScroll: true });
      return;
    }
    if (event.key === "Escape") {
      event.preventDefault();
      event.stopPropagation();
      apvMenu.hidden = true;
      apvBtn.setAttribute("aria-expanded", "false");
      apvBtn.focus({ preventScroll: true });
    }
  });
  /* 执行模式开关（Fast / 电脑）住在「+」面板里，面板每次展开都会重绘，
     所以用事件委托而不是按钮直绑；状态本体在 app 侧，重渲染不会丢。 */
  const handleModeToggle = event => {
    const row = event.target instanceof Element
      ? event.target.closest("#fast-btn, #computer-btn, #vision-btn") : null;
    if (!row) return;
    // 重绘必须推迟到本一次点击事件走完：同步 innerHTML 重建会让正在冒泡的
    // event.target 变成游离节点，document 层的 outside-click 会误判为
    // "点击了面板外面"，把菜单/面板当场关掉。
    const repaint = () => {
      renderAttachPanel();
      if (document.getElementById("composer-add-menu")?.hidden === false) renderAddMenu();
      paintModelBadge();
    };
    setTimeout(repaint, 0);
    if (row.id === "fast-btn") {
      const next = !fastMode;
      setFastMode(next);
      repaint();
      toast(next
        ? "Fast 已开：一轮多动作 · 免逐步审批 · 项目走隔离副本"
        : "Fast 已关：恢复逐步审批与单动作");
      return;
    }
    if (row.id === "computer-btn") {
      const next = !computerUseMode;
      computerUseMode = next;
      repaint();
      toast(next
        ? "电脑使用已开启：模型仍需先申请范围，由你批准会话"
        : "电脑使用已关闭：新任务不会注册 computer 工具");
      return;
    }
    const visionNext = !visionMode;
    visionMode = visionNext;
    repaint();
    toast(visionNext
      ? "视觉检查已开启：截图会发送到设置页配置的视觉模型，按图计费"
      : "视觉检查已关闭：新任务不会注册 vision_inspect");
  };
  document.getElementById("attach-panel")?.addEventListener("click", handleModeToggle);
  document.getElementById("composer-add-menu")?.addEventListener("click", handleModeToggle);
  const plusBtn = document.getElementById("composer-open");
  const attachPanel = document.getElementById("attach-panel");
  plusBtn.addEventListener("click", event => {
    event.stopPropagation();
    apvMenu.hidden = true;
    apvBtn.setAttribute("aria-expanded", "false");
    closeModelMenus();
    closeWorkspaceMention();
    if (attach.open) {
      attach.open = false;
      attach.fromMenu = false;
      renderAttachPanel();
    }
    toggleAddMenu();
  });
  attachPanel.addEventListener("click", event => {
    const back = event.target.closest("[data-attach-back]");
    if (back) {
      event.stopPropagation();
      closeAttachDetail(true);
      return;
    }
    const sum = event.target.closest("[data-attach-sum]");
    if (sum) {
      event.stopPropagation();
      const key = sum.dataset.attachSum;
      attach.openGroup = attach.openGroup === key ? null : key;
      renderAttachPanel();
      return;
    }
    const tplSel = event.target.closest("[data-attach-tpl]");
    if (tplSel) {
      event.stopPropagation();
      setTemplate(tplSel.dataset.attachTpl);
      return;
    }
    const doc = event.target.closest("[data-attach-doc]");
    if (doc) {
      event.stopPropagation(); // 重渲会移走原节点；先止泡，避免 document 误判为外部点击
      if (doc.checked) attach.scope.add(doc.dataset.attachDoc);
      else attach.scope.delete(doc.dataset.attachDoc);
      renderAttachPanel();
      if (intake.active) renderIntake();
      return;
    }
    const addBtn = event.target.closest("[data-attach-source-add]");
    if (addBtn) {
      event.stopPropagation();
      const input = attachPanel.querySelector("[data-attach-source-input]");
      const url = String(input ? input.value : "").trim();
      if (!/^https?:\/\/.+\./.test(url)) { toast("来源必须是合法的 http(s) URL"); return; }
      if (attach.sources.includes(url)) { toast("该来源已添加"); return; }
      if (attach.sources.length >= 5) { toast("最多 5 个来源"); return; }
      attach.sources.push(url);
      attach.sourcesDraft = "";
      renderAttachPanel();
      // intake 草稿的“来源 n/5”读的是同一份状态;面板里增删后草稿要跟着重绘
      if (intake.active) renderIntake();
      return;
    }
    const removeBtn = event.target.closest("[data-attach-source-remove]");
    if (removeBtn) {
      event.stopPropagation();
      attach.sources.splice(Number(removeBtn.dataset.attachSourceRemove), 1);
      renderAttachPanel();
      if (intake.active) renderIntake();
      return;
    }
    event.stopPropagation(); // 面板内部点击不关闭
  });
  attachPanel.addEventListener("input", event => {
    if (event.target.closest("[data-attach-budget]")) readAttachBudgetInputs();
    const sourceInput = event.target.closest("[data-attach-source-input]");
    if (sourceInput) attach.sourcesDraft = sourceInput.value;
    const projectPath = event.target.closest("[data-project-path]");
    if (projectPath) attach.project.path = projectPath.value;
    const verification = event.target.closest("[data-project-verification]");
    if (verification) attach.project.verification = verification.value;
    if (projectPath || verification) saveProjectContext();
  });
  attachPanel.addEventListener("keydown", event => {
    if (event.key !== "Enter") return;
    const sourceInput = event.target.closest("[data-attach-source-input]");
    if (!sourceInput || event.isComposing) return;
    event.preventDefault();
    if (!sourceInput.value.trim()) return;
    attachPanel.querySelector("[data-attach-source-add]")?.click();
    attachPanel.querySelector("[data-attach-source-input]")?.focus();
  });
  const projectComposer = document.getElementById("project-composer");
  projectComposer.addEventListener("click", event => {
    event.stopPropagation();
    if (event.target.closest("[data-project-context-edit]")) {
      attach.projectEditing = true;
      renderProjectComposer();
      projectComposer.querySelector("[data-project-path]")?.focus();
      return;
    }
    if (event.target.closest("[data-project-context-done]")) {
      attach.projectEditing = false;
      saveProjectContext();
      renderProjectComposer();
      document.getElementById("composer-ta")?.focus();
    }
  });
  projectComposer.addEventListener("input", event => {
    if (event.target.matches("[data-project-path]")) attach.project.path = event.target.value;
    if (event.target.matches("[data-project-verification]")) attach.project.verification = event.target.value;
    saveProjectContext();
  });
  projectComposer.addEventListener("keydown", event => {
    const action = commitCancelAction(event); // 判定在 core/keyboard.js（Node 可测）
    if (action === "commit") {
      event.preventDefault();
      attach.projectEditing = false;
      saveProjectContext();
      renderProjectComposer();
      document.getElementById("composer-ta")?.focus();
    }
    if (action === "cancel") {
      attach.projectEditing = false;
      renderProjectComposer();
    }
  });
  modelBtn.addEventListener("click", event => {
    event.stopPropagation();
    if (modelBtn.classList.contains("readonly")) {
      toast("运行中使用当前模型；选择器只对新委托生效");
      return;
    }
    apvMenu.hidden = true;
    if (attach.projectEditing) { attach.projectEditing = false; renderProjectComposer(); }
    // S1 分态：模式决定开哪个菜单，另一个强制关闭——两个节点永不同现
    const chatModelContext = chat.active || govComposerActive();
    const openMenu = chatModelContext ? chatModelMenu : workModelMenu;
    const otherMenu = chatModelContext ? workModelMenu : chatModelMenu;
    if (openMenu.hidden) {
      if (chatModelContext) {
        renderChatModelMenu();
        // 目录变化时才重绘，避免后台刷新打断正在选档的操作。
        loadChatModels().then(changed => {
          if (!changed || openMenu.hidden) return;
          const focus = document.activeElement;
          const modelKey = focus?.dataset.chatmodelPick;
          const effortLevel = focus?.dataset.chatmodelEffortPick;
          const effortFocused = focus?.matches(effortToggleSelector);
          const settingsFocused = focus?.hasAttribute("data-chatmodel-settings");
          renderChatModelMenu();
          placeModelMenu(openMenu);
          if (modelKey) [...openMenu.querySelectorAll("[data-chatmodel-pick]")].find(el => el.dataset.chatmodelPick === modelKey && !el.disabled)?.focus();
          else if (effortLevel) openMenu.querySelector(`[data-chatmodel-effort-pick="${effortLevel}"]`)?.focus();
          else if (effortFocused) openMenu.querySelector(effortToggleSelector)?.focus();
          else if (settingsFocused) openMenu.querySelector("[data-chatmodel-settings]")?.focus();
        });
      } else {
        renderModelMenu();
        refreshWorkModelCatalog().then(changed => {
          if (!changed || openMenu.hidden) return;
          const focus = document.activeElement;
          const modelKey = focus?.dataset.modelPick;
          renderModelMenu();
          placeModelMenu(openMenu);
          if (modelKey) [...openMenu.querySelectorAll("[data-model-pick]")].find(el => el.dataset.modelPick === modelKey && !el.disabled)?.focus();
        });
      }
    }
    otherMenu.hidden = true;
    openMenu.hidden = !openMenu.hidden;
    if (!openMenu.hidden) {
      placeModelMenu(openMenu);
      if (event.detail === 0) {
        const current = openMenu.querySelector(".model-item.active:not(:disabled), [data-chatmodel-pick][aria-pressed='true']");
        (current || openMenu.querySelector("button:not(:disabled)"))?.focus();
      }
    } else modelBtn.focus({ preventScroll: true });
    syncModelMenuAria();
  });
  /* 一个 composer、一个模型胶囊：Work（modelChoice）与 Chat（chatModelChoice）
     原本是两套独立状态，于是在工作区菜单里选了 DeepSeek，切到对话区发消息
     仍然走宿主默认的 mock。任一侧显式选择后同步到另一侧，并两侧都标记 touched，
     宿主默认不再回写。目标目录里没有这个 key 时不同步，避免指向会被后端拒绝的模型。 */
  function syncWorkModelChoice(key) {
    if (typeof key !== "string" || !key) return false;
    if (!modelCatalog.some(model => model.key === key && model.available)) return false;
    modelChoice.key = key;
    modelChoice.touched = true;
    saveModelChoice();
    modelBudget.models = null;
    attach.budget = null;
    return true;
  }
  function syncChatModelChoice(key) {
    if (typeof key !== "string" || !key) return false;
    if (!chatModels.some(model => model.key === key && model.available)) return false;
    chatModelChoice.key = key;
    saveChatModelChoice(true);
    return true;
  }
  /* 对话菜单：模型挑选 + 思考强度 + 设置入口。 */
  chatModelMenu.addEventListener("click", event => {
    const chatSettings = event.target.closest("[data-chatmodel-settings]");
    if (chatSettings) {
      closeChatModelEffort();
      chatModelMenu.hidden = true;
      renderMode("settings");
      activateSettingsSection("model");
      return;
    }
    const effortToggle = event.target.closest(effortToggleSelector);
    if (effortToggle) {
      const expanded = toggleChatModelEffort();
      const selector = expanded ? '[data-chatmodel-effort-pick][aria-pressed="true"]' : effortToggleSelector;
      chatModelMenu.querySelector(selector)?.focus();
      return;
    }
    const effortPick = event.target.closest("[data-chatmodel-effort-pick]");
    if (effortPick) {
      pickChatModelEffort(effortPick.dataset.chatmodelEffortPick);
      chatModelMenu.hidden = true;
      modelBtn.focus({ preventScroll: true });
      return;
    }
    const chatPick = event.target.closest("[data-chatmodel-pick]");
    if (chatPick && !chatPick.disabled) {
      closeChatModelEffort();
      chatModelChoice.key = chatPick.dataset.chatmodelPick;
      chatModelTouched = true;
      saveChatModelChoice();
      // Governance shares Chat preferences, but must leave the Work task and budget intact.
      if (!govComposerActive() && syncWorkModelChoice(chatModelChoice.key)) renderModelMenu();
      renderChatModelMenu();
      paintModelBadge();
      chatModelMenu.hidden = true;
      modelBtn.focus({ preventScroll: true });
    }
  });
  /* 工作菜单：委托模型挑选 + 思考强度档位。 */
  workModelMenu.addEventListener("click", event => {
    const modelSettings = event.target.closest("[data-model-settings]");
    if (modelSettings) {
      workModelMenu.hidden = true;
      renderMode("settings");
      activateSettingsSection("model");
      return;
    }
    const pick = event.target.closest("[data-model-pick]");
    if (pick && !pick.disabled) {
      modelChoice.key = pick.dataset.modelPick;
      modelChoice.touched = true;
      saveModelChoice();
      modelBudget.models = null;
      attach.budget = null;
      if (syncChatModelChoice(modelChoice.key)) renderChatModelMenu();
      renderModelMenu();
      paintModelBadge();
      workModelMenu.hidden = true;
      modelBtn.focus({ preventScroll: true });
      return;
    }
    const effortToggle = event.target.closest("[data-effort-toggle]");
    if (effortToggle) {
      const block = effortToggle.closest(".model-effort");
      if (block) {
        const open = block.classList.toggle("open");
        effortToggle.setAttribute("aria-expanded", open ? "true" : "false");
      }
      return;
    }
    const effort = event.target.closest("[data-effort-pick]");
    if (effort) {
      const entry = modelCatalog.find(m => m.key === effort.dataset.effortModel && m.available && m.supportsEffort);
      if (!entry || !EFFORT_LEVELS.includes(effort.dataset.effortPick)) return;
      modelChoice.key = entry.key;
      modelChoice.effort = effort.dataset.effortPick;
      modelChoice.touched = true;
      saveModelChoice();
      modelBudget.models = null;
      attach.budget = null;
      if (syncChatModelChoice(modelChoice.key)) renderChatModelMenu();
      renderModelMenu();
      paintModelBadge();
    }
  });
}

function bindGlobalActions() {
  const apvBtn = document.getElementById("approval-btn");
  const apvMenu = document.getElementById("approval-menu");
  const modelBtn = document.getElementById("model-btn");
  const chatModelMenu = document.getElementById("chat-model-menu");
  const workModelMenu = document.getElementById("work-model-menu");
  const plusBtn = document.getElementById("composer-open");
  const attachPanel = document.getElementById("attach-panel");
  /* 指针交互期间挂起「+」菜单/面板的重绘：refreshAttachData 的异步刷新
     若恰好落在按下与抬起之间，会把整次点击吞掉（目标节点被替换成游离
     节点）。挂起期间的重绘请求在 mouseup 后统一补发一次。 */
  let pointerBusy = false;
  let pendingChromeRepaint = false;
  document.addEventListener("mousedown", () => { pointerBusy = true; }, true);
  document.addEventListener("mouseup", () => {
    setTimeout(() => {
      pointerBusy = false;
      if (pendingChromeRepaint) {
        pendingChromeRepaint = false;
        // 补发的只是 async refresh 的重绘：两张浮层的开合状态与挂起时一致
        if (attach.open) renderAttachPanel();
        if (document.getElementById("composer-add-menu")?.hidden === false) renderAddMenu();
        paintModelBadge();
      }
    }, 0);
  }, true);
  window.__pointerBusy = () => pointerBusy;
  window.__markPendingChromeRepaint = () => { pendingChromeRepaint = true; };
  document.addEventListener("click", event => {
    // 「+」菜单/面板的异步重绘可能落在点击冒泡的监听器间隙：此时 event.target
    // 已是游离节点，对它判断"点击发生在外部"永远是假，会误关刚点过的菜单。
    if (event.target instanceof Node && !event.target.isConnected) return;
    const summary = event.target.closest?.("details[data-activity-key] > summary, details[data-run-process] > summary");
    if (summary) summary.parentElement.dataset.touched = "1";
    const copyPath = event.target.closest?.("[data-path-copy]");
    if (copyPath) {
      copyText(copyPath.dataset.pathCopy).then(ok => toast(ok ? "路径已复制" : "复制失败"));
      return;
    }
    if (!apvMenu.hidden && !apvBtn.contains(event.target) && !apvMenu.contains(event.target)) apvMenu.hidden = true;
    apvBtn.setAttribute("aria-expanded", apvMenu.hidden ? "false" : "true");
    for (const menu of [chatModelMenu, workModelMenu]) {
      if (!menu.hidden && !modelBtn.contains(event.target) && !menu.contains(event.target)) menu.hidden = true;
    }
    if (attach.open && !plusBtn.contains(event.target) && !attachPanel.contains(event.target)) {
      closeAttachDetail(false);
    }
    const addMenu = document.getElementById("composer-add-menu");
    if (addMenu && !addMenu.hidden && !plusBtn.contains(event.target) && !addMenu.contains(event.target)) {
      closeAddMenu();
    }
    const mentionMenu = document.getElementById("workspace-mention-menu");
    const composerTa = document.getElementById("composer-ta");
    if (workspaceMention.open && composerTa && !composerTa.contains(event.target)
        && mentionMenu && !mentionMenu.contains(event.target)) {
      closeWorkspaceMention();
    }
    const projectComposer = document.getElementById("project-composer");
    if (attach.projectEditing && projectComposer && !projectComposer.contains(event.target)) {
      attach.projectEditing = false;
      renderProjectComposer();
    }
    const slashMenu = document.getElementById("slash-menu");
    const composerBox = document.getElementById("composer-box");
    if (slashMenu && !slashMenu.hidden && composerBox && !composerBox.contains(event.target)) slashMenu.hidden = true;
    if (!event.target.closest(".run-row")) closeRowMenus();

    const projAssign = event.target.closest("[data-proj-assign]");
    if (projAssign) {
      event.stopPropagation();
      const runRow = projAssign.closest("[data-run]");
      const pid = projAssign.dataset.projAssign;
      if (pid === "new") {
        closeRowMenus();
        addProject();
        return;
      }
      if (runRow) assignRunProject(runRow.dataset.run, pid);
      closeRowMenus();
      renderProjects();
      renderRuns();
      return;
    }
    if (!document.getElementById("foot-menu").hidden
        && !event.target.closest("#user-btn") && !event.target.closest("#foot-menu")) {
      document.getElementById("foot-menu").hidden = true;
      document.getElementById("user-btn")?.setAttribute("aria-expanded", "false");
    }
    // 侧栏 nav-item / 治理面切换器(治理台/团队/审计台) / S2.1 区切换器 /
    // W1 对话卡跳转共用 data-open → renderMode 一条路。
    // 从区切换器进入 Governance 时回到对话面；审计台是复核时的显式选择。
    if (event.target.closest('.zone-btn[data-open="gov"]')) govSurface = "dialog";
    const navOpen = event.target.closest(".nav-item[data-open], .gov-surface-btn[data-open], .zone-btn[data-open], .wcard-jump[data-open], .side-market[data-open]");
    if (navOpen) { renderMode(navOpen.dataset.open); return; }
    // 对话作业卡 → 团队频道里的同一条 run（同一运行流，不另开详情）。
    const caseButton = event.target.closest("[data-case-open]");
    if (caseButton) { openWorkCase(caseButton); return; }
    const casePage = event.target.closest("[data-case-page]");
    if (casePage) { loadCases(casePage.closest("[data-case-rows]"), Number(casePage.dataset.casePage)); return; }
    if (event.target.closest("[data-case-home]")) {
      newGovDialog();
      const panel = document.querySelector("[data-case-list]");
      if (panel) panel.open = true;
      return;
    }
    const govRunFocus = event.target.closest("[data-gov-run-focus]");
    if (govRunFocus) { focusGovRun(govRunFocus.dataset.govRunFocus); return; }
    // 发现卡/链卡 → 按 audit id 定位对应运行；判断卡 → 打开统一运行流。
    const govRunByAudit = event.target.closest("[data-gov-run-by-audit]");
    if (govRunByAudit) {
      focusGovRunByAudit(govRunByAudit.dataset.govRunByAudit);
      return;
    }
    if (event.target.closest("[data-gov-channel]")) {
      showGovSurface("team");
      if (!railOpen) setChromeState({ rail: true });
      return;
    }
    // G1 治理台:作业卡/记录卡的「查看证据」锚进审计台对应 bundle(深链预选)。
    const govBundle = event.target.closest("[data-gov-open-bundle]");
    if (govBundle) {
      const dir = govBundle.dataset.govOpenBundle;
      if (location.hash === "#/audit/" + dir) renderMode("audit");
      else location.hash = "#/audit/" + dir;
      return;
    }
    // 治理区历史行:在治理台对话内打开该记录(发现卡落卡流,可继续处置/
    // 派修复/重挖)——「查看证据」才是进审计台密集视图的出口。
    const govHist = event.target.closest("[data-gov-hist]");
    if (govHist && govHist.dataset.govHist) {
      openGovRecord(govHist.dataset.govHist);
      return;
    }
    // 治理对话提案卡：确认发起（宿主侧 confirm）/ 本地忽略。
    const govConfirm = event.target.closest("[data-gov-confirm]");
    if (govConfirm && govConfirm.dataset.govConfirm) {
      confirmGovProposal(govConfirm.dataset.govConfirm);
      return;
    }
    const govDismiss = event.target.closest("[data-gov-dismiss]");
    if (govDismiss && govDismiss.dataset.govDismiss) {
      dismissGovProposal(govDismiss.dataset.govDismiss);
      return;
    }
    const govPaneClose = event.target.closest("[data-gov-pane-close]");
    if (govPaneClose) {
      closeGovAuditPane();
      return;
    }
    // 分栏里的「判断汇总」：卡片落进对话流（与 /判断 同一条路径），
    // 判断记录页仍从那张卡进入，不因为审计台移出侧栏而断链。
    const govJudgmentsDialog = event.target.closest("[data-gov-judgments-dialog]");
    if (govJudgmentsDialog) {
      showGovJudgments("dialog");
      return;
    }
    // 审计台:严重度筛选 / 发现行选中 / 关闭详情 / 链 / 判断汇总
    const govMode = event.target.closest("[data-gov-mode]");
    if (govMode) {
      const next = ["dialog", "team", "audit", "workbench", "evolution"].includes(govMode.dataset.govMode)
        ? govMode.dataset.govMode : "dialog";
      if (govMode.closest(".sidebar")) setMobileNavigation(false);
      showGovSurface(next);
      return;
    }
    const evoDemo = event.target.closest("[data-evo-demo]");
    if (evoDemo) {
      runEvolutionDemo();
      return;
    }
    const evoPromote = event.target.closest("[data-evo-promote]");
    if (evoPromote && evoPromote.dataset.evoPromote) {
      promoteEvolution(evoPromote.dataset.evoPromote);
      return;
    }
    const evoRollback = event.target.closest("[data-evo-rollback]");
    if (evoRollback) {
      rollbackEvolution();
      return;
    }
    const govTargetsToggle = event.target.closest("[data-gov-targets-toggle]");
    if (govTargetsToggle) {
      const pop = document.getElementById("gov-audit-targets");
      if (pop) {
        pop.hidden = !pop.hidden;
        govTargetsToggle.setAttribute("aria-expanded", String(!pop.hidden));
        if (!pop.hidden) document.getElementById("gov-target-search")?.focus();
      }
      return;
    }
    const govTeamTab = event.target.closest("[data-gov-team-tab]");
    if (govTeamTab) {
      setGovTeamTab(govTeamTab.dataset.govTeamTab || "");
      return;
    }
    const govTarget = event.target.closest("[data-gov-target-dir]");
    if (govTarget) {
      openGovRecord(govTarget.dataset.govTargetDir || "");
      closeGovTargetPopover();
      return;
    }
    const govEvidenceJump = event.target.closest("[data-gov-evidence-jump]");
    if (govEvidenceJump) {
      const evidence = document.getElementById("gov-audit-evidence");
      if (evidence) {
        evidence.scrollIntoView({ block: "start", behavior: "smooth" });
        return;
      }
      // 调查分栏里没有证据与签名链（那属于独立审计视图）：带上当前发现过去，
      // 让「展开证据」在任何入口都有真实出口，而不是点完没反应。
      const dir = govWork.dir;
      if (!dir) { toast("尚未选择审计目标"); return; }
      govWork.pendingFinding = govWork.finding || "";
      const hash = "#/audit/" + dir;
      if (location.hash === hash) renderMode("audit");
      else location.hash = hash;
      return;
    }
    const govRoutineDelete = event.target.closest("[data-gov-routine-delete]");
    if (govRoutineDelete) {
      deleteGovRoutine(govRoutineDelete.dataset.govRoutineDelete);
      return;
    }
    const govBotBack = event.target.closest("[data-gov-bot-back]");
    if (govBotBack) {
      showGovSurface("team");
      return;
    }
    const govBotOpen = event.target.closest("[data-gov-bot-open]");
    if (govBotOpen) {
      openGovBotDetail(govBotOpen.dataset.govBotOpen);
      return;
    }
    const govRunApprove = event.target.closest("[data-gov-run-approve]");
    if (govRunApprove) {
      decideGovRun(govRunApprove.dataset.govRunApprove, true);
      return;
    }
    const planApprove = event.target.closest("[data-gov-plan-approve]");
    if (planApprove) {
      decideGovPlan(planApprove.dataset.govPlanApprove, "approve");
      return;
    }
    const planReject = event.target.closest("[data-gov-plan-reject]");
    if (planReject) {
      decideGovPlan(planReject.dataset.govPlanReject, "reject");
      return;
    }
    const planCancel = event.target.closest("[data-gov-plan-cancel]");
    if (planCancel) {
      decideGovPlan(planCancel.dataset.govPlanCancel, "cancel");
      return;
    }
    const govRunReject = event.target.closest("[data-gov-run-reject]");
    if (govRunReject) {
      decideGovRun(govRunReject.dataset.govRunReject, false);
      return;
    }
    const swarmCancel = event.target.closest("[data-gov-swarm-cancel]");
    if (swarmCancel) {
      govSwarmAction(swarmCancel.dataset.govSwarmCancel, "cancel");
      return;
    }
    const swarmRetry = event.target.closest("[data-gov-swarm-retry]");
    if (swarmRetry) {
      govSwarmAction(swarmRetry.dataset.govSwarmRetry, "retry");
      return;
    }
    const govSkillRun = event.target.closest("[data-gov-skill-run]");
    if (govSkillRun) {
      teachFromRun(govSkillRun.dataset.govSkillRun);
      return;
    }
    const govExplain = event.target.closest("[data-gov-explain]");
    if (govExplain) {
      explainGovRun(govExplain.dataset.govExplain);
      return;
    }
    const govSkillSchedule = event.target.closest("[data-gov-skill-schedule]");
    if (govSkillSchedule) {
      scheduleGovSkill(govSkillSchedule.dataset.govSkillSchedule);
      return;
    }
    const govSkillDelete = event.target.closest("[data-gov-skill-delete]");
    if (govSkillDelete) {
      deleteGovSkill(govSkillDelete.dataset.govSkillDelete);
      return;
    }
    const govBotPick = event.target.closest("[data-gov-bot-pick]");
    if (govBotPick) {
      govBotSelected = govBotPick.dataset.govBotPick || "auditor";
      const select = document.getElementById("gov-bot-select");
      if (select) select.value = govBotSelected;
      syncGovBotDispatch();
      const input = document.getElementById("gov-bot-target");
      if (input) {
        input.scrollIntoView({ block: "center", behavior: "smooth" });
        input.focus();
      }
      return;
    }
    const govSev = event.target.closest("[data-gov-sev]");
    if (govSev) {
      govWork.severity = govSev.dataset.govSev || "all";
      paintGovWorkbench();
      return;
    }
    const govFinding = event.target.closest("[data-gov-finding]");
    if (govFinding) {
      govWork.finding = govFinding.dataset.govFinding || "";
      paintGovWorkbench();
      paintGovAuditPane();
      if(matchMedia("(max-width: 1000px)").matches)document.getElementById("gov-detail-host")?.scrollIntoView({block:"start",behavior:"instant"});
      return;
    }
    const govDetailClose = event.target.closest("[data-gov-detail-close]");
    if (govDetailClose) {
      const id=govWork.finding;
      govWork.finding = "";
      paintGovWorkbench();
      paintGovAuditPane();
      [...document.querySelectorAll("[data-gov-finding]")].find(el=>el.dataset.govFinding===id)?.focus();
      return;
    }
    const govChain = event.target.closest("[data-gov-chain]");
    if (govChain) {
      showGovChain(govChain.dataset.govChain || govWork.dir, "audit");
      return;
    }
    const govJudgments = event.target.closest("[data-gov-judgments]");
    if (govJudgments) {
      showGovJudgments("audit");
      return;
    }
    // 治理命令提示条:填充命令词(等操作员补参数后按 ↵),不直接执行
    const govEvents=event.target.closest("[data-gov-load-events]");
    if(govEvents){loadGovJobEvents(govEvents.dataset.govLoadEvents);return;}
    const govFill = event.target.closest("[data-gov-fill]");
    if (govFill) {
      const ta = document.getElementById("composer-ta");
      if (ta) {
        ta.value = govFill.dataset.govFill;
        closeGovPicker();autosize(ta);paintGovInput();
        ta.focus();
      }
      return;
    }
    // Fixer 写路径：补丁先隔离验证，批准后才应用并复扫。
    const historyButton = event.target.closest("[data-fix-history]");
    if (historyButton) { listRepairs(historyButton); return; }
    const repair = event.target.closest("[data-fix-read], [data-fix-refresh]");
    if (repair) {
      const box = repair.closest(".gov-fix-box");
      if (!box._creating) pollGovFix(box, repair.dataset.fixRead || repair.dataset.fixRefresh, !!repair.dataset.fixRead);
      return;
    }
    const fixDelegate = event.target.closest("[data-gov-fix-delegate]");
    if (fixDelegate) { startGovFixDelegate(fixDelegate); return; }
    const fixSubmit = event.target.closest("[data-gov-fix-submit]");
    if (fixSubmit) { submitGovFix(fixSubmit); return; }
    const fixApprove = event.target.closest("[data-gov-fix-approve]");
    if (fixApprove) { decideGovFix(fixApprove, true); return; }
    const fixReject = event.target.closest("[data-gov-fix-reject]");
    if (fixReject) { decideGovFix(fixReject, false); return; }
    // S1 修洞闭环:发现 → Work 委托(目标带发现上下文,验证目标由操作员在确认页补)
    const govRepair = event.target.closest("[data-gov-repair]");
    if (govRepair) {
      const dir = govRepair.dataset.dir;
      const fid = govRepair.dataset.govRepair;
      const meta = govFindings.get(dir);
      const finding = meta && meta.findings.find(f => f.finding_id === fid);
      if (!finding) { toast("发现上下文缺失，请先重新挖洞"); return; }
      const severity = { high: "高", medium: "中", low: "低" }[finding.severity] || finding.severity || "";
      // 自动挂项目:修复运行拿到的是目标的隔离副本(基线 git),否则 agent
      // 在空 workspace 里根本看不到要修的文件。终态后可一键把补丁应用回原目录。
      if (meta.target) {
        attach.project.path = meta.target;
        attach.project.verification = "";
      }
      (async () => {
        // 把 POC 证据摘要注入目标:agent 在隔离副本里无法读 work/audit
        // (work/ 被拷贝排除),不注入摘要它就无从得知具体文件与行号。
        let evidenceNote = "";
        try {
          const pocRef = (finding.poc_refs || [])[0];
          if (pocRef) {
            const r = await fetch(`/api/audit/evidence/${encodeURIComponent(dir)}/${encodeURIComponent(pocRef)}`, { cache: "no-store" });
            const record = r.ok ? await r.json() : null;
            const note = String((record && (record.notes || record.expectation)) || "").replace(/\s+/g, " ").trim();
            if (note) evidenceNote = note.slice(0, 600);
          }
        } catch { /* 证据拉取失败不阻断派修 */ }
        // 服务端 objective 上限 600 字符；证据摘要只能吃剩余预算，
        // 否则"头 + 证据 + 尾"超限会让委托直接 400。
        const head = [
          `修复审计发现 ${fid}（${finding.category || "?"} · ${finding.root_cause_group || "?"} · ${severity}）`,
          meta.target ? `审计目标：${meta.target}` : "",
          "你的工作区是审计目标的隔离副本（work/ 等目录不在副本内，不要去找审计记录文件）。",
        ].filter(Boolean).join("\n");
        const tail = "要求：在工作区副本里定位并修复根因（不掩盖症状）；优先最小改动，保持现有行为，跑通相关测试后写清改了什么。";
        const evidenceBudget = 600 - head.length - tail.length - 2;
        const evidence = evidenceNote && evidenceBudget > 20
          ? `证据摘要：${evidenceNote.slice(0, evidenceBudget - "证据摘要：".length)}`
          : "";
        const objective = [head, evidence, tail].filter(Boolean).join("\n");
        startIntake(objective);
      })();
      return;
    }
    // S1 修洞闭环:修复后重新挖洞——同目标再审计,回归对比看 fixed / regressed
    const govRedig = event.target.closest("[data-gov-redig]");
    if (govRedig) {
      const dir = govRedig.dataset.govRedig;
      const meta = govFindings.get(dir);
      if (!meta || !meta.target) { toast("审计目标缺失，无法重新挖洞"); return; }
      startGovAudit(meta.target, { surface: "audit" });
      return;
    }
    // G2 治理台发现卡:处置下拉 change 事件在 document 级委托(见下方
    // bindGovDisposition),落 POST /api/audit/disposition → 服务端原子写盘+落链。
    // 对话内写工具的逐调用审批（agentic chat）
    const toolAct = event.target.closest("[data-tool-approval]");
    if (toolAct) {
      event.stopPropagation();
      void decideChatTool(toolAct);
      return;
    }
    const sectionToggle = event.target.closest("[data-section-toggle]");
    if (sectionToggle) { toggleSection(sectionToggle); return; }
    if (event.target.closest("[data-quickstart-close]")) { dismissQuickStart(); return; }
    const quick = event.target.closest("[data-quickstart]");
    if (quick) { quickStartGo(quick.dataset.quickstart); return; }
    const chatPin = event.target.closest("[data-chat-pin]");
    if (chatPin) { toggleChatPin(chatPin.dataset.chatPin); return; }
    const chatDelete = event.target.closest("[data-chat-delete]");
    if (chatDelete) { handleChatDelete(chatDelete.dataset.chatDelete, chatDelete); return; }
    if (event.target.closest("[data-chat-more]")) { loadChatThreads(false); return; }
    const chatRow = event.target.closest("#chat-nav [data-chat-id]");
    if (chatRow) { openChat(chatRow.dataset.chatId); return; }
    const chatEdit = event.target.closest("[data-chat-edit]");
    if (chatEdit) { beginChatEdit(chatEdit.dataset.chatEdit); return; }
    const chatSave = event.target.closest("[data-chat-save]");
    if (chatSave) { saveChatEdit(chatSave.dataset.chatSave); return; }
    if (event.target.closest("[data-chat-cancel]")) { cancelChatEdit(); return; }
    const chatRegen = event.target.closest("[data-chat-regen]");
    if (chatRegen) { regenerateChat(chatRegen.dataset.chatRegen); return; }
    const govCopy = event.target.closest("[data-gov-copy]");
    if (govCopy) {
      const message = govChatMessage(govCopy.dataset.govCopy);
      if (message) copyText(chatVisibleText(message.text)).then(ok => toast(ok ? "已复制回答" : "复制失败"));
      return;
    }
    const chatCopy = event.target.closest("[data-chat-copy]");
    if (chatCopy) { copyChatMessage(chatCopy.dataset.chatCopy); return; }
    const chatDelegate = event.target.closest("[data-chat-delegate]");
    if (chatDelegate) { delegateChatMessage(chatDelegate.dataset.chatDelegate); return; }
    const cardStart = event.target.closest("[data-run-start]");
    if (cardStart) { startCardRun(cardStart.dataset.runStart); return; }
    const cardCancel = event.target.closest("[data-run-cancel]");
    if (cardCancel) { dismissCard(cardCancel.dataset.runCancel); return; }
    const cardAgain = event.target.closest("[data-run-reconsider]");
    if (cardAgain) { reconsiderCard(cardAgain.dataset.runReconsider); return; }
    const cardMode = event.target.closest("[data-run-mode]");
    if (cardMode) {
      const holder = cardMode.closest("[data-run-card]");
      if (holder) {
        readCardDraft(holder.dataset.runCard);
        cardState(holder.dataset.runCard).mode = cardMode.dataset.runMode;
        paintCard(holder.dataset.runCard);
      }
      return;
    }
    const cardAllow = event.target.closest("[data-run-allow]");
    if (cardAllow) {
      const holder = cardAllow.closest("[data-run-card]");
      if (holder) decideFromCard(holder.dataset.runCard, cardAllow.dataset.runAllow, true);
      return;
    }
    const cardDeny = event.target.closest("[data-run-deny]");
    if (cardDeny) {
      const holder = cardDeny.closest("[data-run-card]");
      if (holder) decideFromCard(holder.dataset.runCard, cardDeny.dataset.runDeny, false);
      return;
    }
    const cardStop = event.target.closest("[data-run-stop]");
    if (cardStop) { stopFromCard(cardStop.dataset.runStop); return; }
    const cardOpen = event.target.closest("[data-run-open]");
    if (cardOpen) { openRunFromCard(cardOpen.dataset.runOpen); return; }
    const chatRemove = event.target.closest("[data-chat-attach-remove]");
    if (chatRemove) {
      const index = Number(chatRemove.dataset.chatAttachRemove);
      if (Number.isInteger(index)) chat.attachments.splice(index, 1);
      renderChatAttachChips();
      paintSendState();
      return;
    }
    if (event.target.closest("#new-run")) { newChat(); return; }
    const stageSuggestion = event.target.closest("[data-stage-prompt]");
    if (stageSuggestion) {
      const field = document.getElementById("composer-ta");
      if (field) {
        field.value = stageSuggestion.dataset.stagePrompt || "";
        field.dispatchEvent(new Event("input", { bubbles: true }));
        field.focus();
      }
      return;
    }
    if (event.target.closest("#gov-new-dialog")) { newGovDialog(); return; }
    if (event.target.closest("#send")) {
      if (zkComposer && zkComposer.handlePrimaryClick(event)) return;
      if (chat.active && chat.streaming) { stopChat(); return; }
      if (govComposerActive() && govChat.streaming) { stopGovChat(); return; }
      composerSubmit();
      return;
    }
    if (event.target.closest("#run-chip")) { stopRun(); return; }
    if (event.target.closest("#chain-badge")) { reverify(); return; }
    if (event.target.closest("[data-rail-close]")) { closeRailPanel(); return; }
    if (event.target.closest("#report-close") || event.target.closest("[data-report-close]")) { closeReport(); return; }
    if (event.target.closest("#report-print")) { printReport(); return; }
    if (event.target.closest("#report-download")) { downloadReport(); return; }
    if (event.target.closest("#foot-palette")) { openPalette(); return; }
    if (event.target.closest("#settings-btn") || event.target.closest("#foot-settings")) { toggleSettingsPage(); return; }
    if (event.target.closest("#settings-mobile")) { renderMode("settings"); return; }
  });
  document.addEventListener("input", event => {
    const field = event.target.closest("[data-run-goal], [data-run-sources]");
    if (!field) return;
    const holder = field.closest("[data-run-card]");
    if (!holder) return;
    readCardDraft(holder.dataset.runCard);
  });
}

function bindNavigation() {
  const palInput = document.getElementById("palette-input");
  palInput.addEventListener("input", () => { resetPaletteActive(); });
  palInput.addEventListener("keydown", event => {
    if (event.key === "ArrowDown") { event.preventDefault(); paletteNav(1); }
    else if (event.key === "ArrowUp") { event.preventDefault(); paletteNav(-1); }
    else if (event.key === "Enter") { event.preventDefault(); runPaletteItem(activeIndex()); }
    else if (event.key === "Escape") { event.preventDefault(); closePalette(); }
    else if (event.key === "Tab") { event.preventDefault(); palInput.focus(); }
  });
  document.getElementById("palette").addEventListener("click", event => {
    if (event.target.closest("[data-palette-close]")) { closePalette(); return; }
    const item = event.target.closest("[data-idx]");
    if (item) runPaletteItem(Number(item.dataset.idx));
  });
  document.getElementById("palette").addEventListener("mousemove", event => {
    const item = event.target.closest("[data-idx]");
    if (!item) return;
    const index = Number(item.dataset.idx);
    setActiveIndex(index);
  });
  document.getElementById("approval-menu").addEventListener("click", event => {
    const button = event.target.closest("[data-approval-mode]");
    if (!button) return;
    const changed = button.dataset.approvalMode !== approvalMode;
    setApprovalMode(button.dataset.approvalMode);
    document.getElementById("approval-menu").hidden = true;
    document.getElementById("approval-btn").setAttribute("aria-expanded", "false");
    document.getElementById("approval-btn").focus({ preventScroll: true });
    const s = activeSession();
    if (changed && chat.active) toast(`权限已切换为${approvalTitle()} · 下一条消息生效`);
    else if (changed && s && s.running) toast("已切换 · 下一个任务生效");
  });
  // 运行行出现在两处（主列表 + 置顶段），事件委托绑在侧栏容器上
  const sidebarContainer = document.querySelector(".sidebar");
  sidebarContainer.addEventListener("click", event => {
    const moreBtn = event.target.closest("[data-more]");
    if (moreBtn) {
      event.stopPropagation();
      const row = moreBtn.closest("[data-run]");
      const menu = row && row.querySelector(".row-menu");
      if (!menu) return;
      const wasHidden = menu.hidden;
      closeRowMenus();
      menu.hidden = !wasHidden;
      if (!menu.hidden) {
        const del = menu.querySelector('[data-row-act="delete"]');
        if (del) { del.textContent = "删除"; delete del.dataset.confirm; }
      }
      return;
    }
    const rowAct = event.target.closest("[data-row-act]");
    if (rowAct) {
      event.stopPropagation();
      const row = rowAct.closest("[data-run]");
      if (!row) return;
      const label = row.querySelector("[data-name]");
      const act = rowAct.dataset.rowAct;
      if (act === "pin") { closeRowMenus(); togglePin(row.dataset.run); }
      else if (act === "rename") { closeRowMenus(); startRename(row.dataset.run, label); }
      else if (act === "delete") {
        if (rowAct.dataset.confirm === "1") { closeRowMenus(); deleteRun(row.dataset.run); }
        else { rowAct.dataset.confirm = "1"; rowAct.textContent = "确认删除？"; }
      }
      else if (act === "project") {
        const pid = getRunProject(row.dataset.run);
        const projectList = getProjects();
        menu.innerHTML = '<div class="row-menu-title">移动到项目</div>'
          + (projectList.length
            ? projectList.map(prj => '<button data-proj-assign="' + esc(prj.id) + '">' + esc(prj.name)
              + (pid === prj.id ? ' ✓' : '') + '</button>').join("")
            : '<div class="dim" style="padding:4px 10px">还没有项目</div>')
          + '<button data-proj-assign="new">＋ 新建项目…</button>';
        return;
      }
      return;
    }
    if (event.target.closest("[data-more-older]")) { setOlderOpen(true); renderRuns(); return; }
    if (event.target.closest("[data-collapse-older]")) { setOlderOpen(false); renderRuns(); return; }
    const row = event.target.closest("[data-run]");
    if (!row) return;
    if (event.target.closest(".row-menu") || event.target.closest(".rename-input")) return;
    selectRun(row.dataset.run);
  });
  // Projects 段落只有一个宿主（统一侧栏）：项目展开/运行嵌套/创建与设置都在这里。
  {
    const el = document.getElementById("chat-projects");
    if (el) el.addEventListener("click", async event => {
      const target = event.target;
      if (target.closest("[data-proj-add]")) {
        event.stopPropagation();
        beginProjectCreate();
        return;
      }
      if (target.closest("[data-proj-cancel]")) {
        cancelProjectForm();
        return;
      }
      const edit = target.closest("[data-proj-edit]");
      if (edit) {
        event.stopPropagation();
        beginProjectEdit(edit.dataset.projEdit);
        return;
      }
      const run = target.closest("[data-proj-run]");
      if (run) {
        event.stopPropagation();
        const project = getProject(run.dataset.projRun);
        if (!project) return;
        if (!String(project.verification || "").trim()) {
          beginProjectEdit(project.id);
          toast("这个项目还没有验证命令，先补一条再启动运行");
          return;
        }
        startWorkRun(project);
        return;
      }
      const archive = target.closest("[data-proj-archive]");
      if (archive) {
        event.stopPropagation();
        const project = getProject(archive.dataset.projArchive);
        if (!project) return;
        // 两步确认，与运行删除同型；不用原生 confirm（设计系统不一致）。
        if (archive.dataset.confirm !== "1") {
          archive.dataset.confirm = "1";
          archive.textContent = "确认归档？";
          return;
        }
        try {
          await postJson("/api/projects/archive", { id: project.id });
          // 归档的是当前绑定项目时必须清掉 composer 上下文，
          // 否则下一次提交带着已归档的 project_id，必然 400。
          if (attach.project.projectId === project.id) {
            attach.project = { path: "", verification: "", projectId: "", name: "" };
            saveProjectContext();
            renderProjectComposer();
            const input = document.getElementById("composer-ta");
            if (input) input.placeholder = "描述你想完成的任务…";
          }
          cancelProjectForm();
          await loadProjects();
          renderRuns();
          toast("项目已归档");
        } catch (error) {
          toast("归档失败：" + error.message);
        }
        return;
      }
      const toggle = target.closest("[data-proj-toggle]");
      if (toggle) {
        event.stopPropagation();
        const projectId = toggle.dataset.projToggle;
        const selected = toggleProject(projectId);
        const project = getProject(projectId);
        if (selected && project) {
          bindProjectContext(project);
          const input = document.getElementById("composer-ta");
          if (input) {
            input.placeholder = `在「${project.name || "项目"}」中要完成什么？`;
            input.focus();
          }
        } else if (attach.project.projectId === projectId) {
          attach.project = { path: "", verification: "", projectId: "", name: "" };
          saveProjectContext();
          renderProjectComposer();
          const input = document.getElementById("composer-ta");
          if (input) input.placeholder = "描述你想完成的任务…";
        }
      }
    });
    if (el) el.addEventListener("submit", async event => {
      const form = event.target.closest("[data-proj-form]");
      if (!form) return;
      event.preventDefault();
      const data = new FormData(form);
      const payload = {
        name: String(data.get("name") || "").trim(),
        verification: String(data.get("verification") || "").trim(),
      };
      const editId = form.dataset.projEditId || "";
      try {
        if (editId) {
          await postJson("/api/projects/update", { id: editId, ...payload });
          cancelProjectForm();
          await loadProjects();
          toast("项目已保存");
        } else {
          payload.path = String(data.get("path") || "").trim();
          const created = await postJson("/api/projects", payload);
          cancelProjectForm();
          await loadProjects();
          if (created && created.id) {
            toggleProject(created.id);
            const project = getProject(created.id);
            if (project) bindProjectContext(project);
          }
          toast("项目已创建");
        }
      } catch (error) {
        toast("项目保存失败：" + error.message);
      }
    });
  }
  sidebarContainer.addEventListener("keydown", event => {
    if (event.key !== "Enter" && event.key !== " ") return;
    // Chat rows are composite div controls because they carry pin/delete
    // buttons; activate only when the row itself—not an inner action—has focus.
    const chatRow = event.target.closest("#chat-nav [data-chat-id], [data-pin-nav] [data-chat-id]");
    if (chatRow && event.target === chatRow) {
      event.preventDefault();
      openChat(chatRow.dataset.chatId);
      return;
    }
    const row = event.target.closest("[data-run]");
    if (!row || event.target !== row) return;
    if (event.key === "Enter" || event.key === " ") {
      event.preventDefault();
      selectRun(row.dataset.run);
    }
  });
  sidebarContainer.addEventListener("dblclick", event => {
    const label = event.target.closest("[data-name]");
    if (!label) return;
    const row = label.closest("[data-run]");
    if (!row) return;
    event.stopPropagation();
    startRename(row.dataset.run, label);
  });
  document.getElementById("tabs").addEventListener("click", event => {
    const close = event.target.closest("[data-tabclose]");
    if (close) { event.stopPropagation(); closeSessionTab(close.dataset.tabclose); return; }
    const tab = event.target.closest("[data-tab]");
    if (!tab) return;
    const id = tab.dataset.tab;
    if (store.key === "run:" + id && activeSession() === sessions.get(id)) return;
    const s = sessions.get(id);
    if (s) openLive(id, s.objective, s.template);
  });
}

function bindEvidence() {
  document.getElementById("rail-tabs").addEventListener("click", event => {
    const button = event.target.closest("[data-tab]");
    if (!button) return;
    railTab = button.dataset.tab;
    const trace = shownTrace();
    if (trace) renderRail(trace, store.check || { ok: false, reason: "" });
  });
  document.getElementById("rail-body").addEventListener("click", async event => {
    const copy = event.target.closest("[data-copy]");
    if (copy) {
      const ok = await copyText(copy.dataset.copy);
      toast(ok ? "哈希已复制" : "复制失败");
      return;
    }
    if (event.target.closest("[data-copy-raw]")) {
      const trace = shownTrace();
      if (!trace) return;
      const ok = await copyText(JSON.stringify(trace, null, 2));
      toast(ok ? "原文已复制" : "复制失败");
      return;
    }
    if (event.target.closest("[data-download-raw]")) {
      const trace = shownTrace();
      if (!trace) return;
      const blob = new Blob([JSON.stringify(trace, null, 2)], { type: "application/json" });
      const url = URL.createObjectURL(blob);
      const link = document.createElement("a");
      link.href = url; link.download = "trace.json"; link.click();
      URL.revokeObjectURL(url);
      return;
    }
    const chip = event.target.closest("[data-rail-filter]");
    if (chip) {
      railFilter = chip.dataset.railFilter;
      localStorage.setItem("fa.railFilter", railFilter);
      const trace = shownTrace();
      if (trace) renderRail(trace, store.check || { ok: false, reason: "" });
      return;
    }
    const toggle = event.target.closest("[data-ev-group]");
    if (toggle) {
      const round = Number(toggle.dataset.evGroup);
      if (evExpanded.has(round)) evExpanded.delete(round); else evExpanded.add(round);
      const trace = shownTrace();
      if (trace) renderRail(trace, store.check || { ok: false, reason: "" });
    }
  });
}

const artifactWorkspace = createArtifactWorkspace();
const previewPane = createPreviewPane({
  // Opening the preview sidebar closes the task rail (one right panel at a time).
  onOpen: () => { if (railOpen) closeRailPanel(); },
});
previewCollapse = () => previewPane.close();
previewRetainRun = (runId) => previewPane.retainRun(runId);
function openHtmlPreview(runId, path) { previewPane.open(runId, path); }

async function handleProjectControls(event) {
  const previewButton = event.target.closest("[data-preview-path]");
  if (previewButton) {
    artifactWorkspace.close();
    previewPane.open(previewButton.dataset.previewRun, previewButton.dataset.previewPath);
    return;
  }
  if (artifactWorkspace.handleClick(event)) { previewPane.close(); return; }
  const codeCopy = event.target.closest("[data-chat-code-copy]");
  if (codeCopy) {
    const code = codeCopy.closest(".chat-code-wrap, .aw-code-block")?.querySelector("pre code");
    const ok = await copyText(code ? code.textContent : "");
    toast(ok ? "代码已复制" : "复制失败");
    return;
  }
  const code = event.target.closest("[data-open-artifact-code]");
  if (code) {
    const block = code.parentElement.querySelector("pre > code");
    if (block) artifactWorkspace.openText(block.textContent, block.dataset.lang || "txt");
    return;
  }
  const htmlButton = event.target.closest("[data-project-html]");
  if (htmlButton) {
    const runId = htmlButton.dataset.runId || projectRunId(shownTrace());
    artifactWorkspace.close();
    openHtmlPreview(runId, htmlButton.dataset.projectHtml || "");
    return;
  }
  const deliverButton = event.target.closest("[data-project-deliver]");
  if (deliverButton) {
    // 两击确认：应用、撤销、推送、开 PR 都会改动原目录或触达外部，第一次
    // 点击只进入待确认态；文案由状态条按动作给出。
    if (deliverButton.dataset.armed !== "1") {
      deliverButton.dataset.armed = "1";
      const restore = deliverButton.textContent;
      deliverButton.textContent = deliverButton.dataset.confirm || "再点一次确认";
      setTimeout(() => {
        if (deliverButton.dataset.armed === "1") {
          deliverButton.dataset.armed = "0";
          deliverButton.textContent = restore;
        }
      }, 4000);
      return;
    }
    deliverButton.dataset.armed = "0";
    const owner = deliverButton.closest("[data-project-result], [data-project-work]");
    const taskId = owner?.dataset.projectResult || owner?.dataset.projectWork || "";
    const runId = taskId.startsWith("task-") ? taskId.slice(5) : projectRunId(shownTrace());
    if (!runId) { toast("找不到运行 id"); return; }
    const action = deliverButton.dataset.projectDeliver;
    const route = {
      apply: "apply-patch", "apply-branch": "apply-patch",
      revert: "revert-patch", push: "publish", pr: "publish",
    }[action];
    const body = {
      apply: { mode: "working-tree" },
      "apply-branch": { mode: "branch", branch: `fixaccept/${runId.slice(-8)}` },
      revert: {},
      push: { target: "push", confirm: true },
      pr: { target: "pr", confirm: true },
    }[action] || {};
    if (!route) { toast("未知的交付动作"); return; }
    (async () => {
      try {
        const r = await fetch(`/api/runs/${encodeURIComponent(runId)}/${route}`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(body),
        });
        const data = await r.json().catch(() => ({}));
        if (!r.ok) throw new Error(data.error || `HTTP ${r.status}`);
        const done = {
          apply: "补丁已应用到原项目",
          "apply-branch": `已创建分支 ${data.branch || ""} 并提交`,
          revert: "已撤销",
          push: `已推送分支 ${data.branch || ""}`,
          pr: data.pr_created ? `Pull Request：${data.pr_url || "已创建"}` : (data.compare_url ? "已生成 compare 链接" : "已推送，未开 PR"),
        }[action] || "已完成";
        toast(done);
        // 状态条从服务端回执重建：重新拉取 project（含 delivery）并重绘。
        const trace = shownTrace();
        if (trace) {
          trace.project = { ...(trace.project || {}), loading: true };
          await loadProjectDelivery(trace);
          refreshProjectViews(trace);
        }
      } catch (error) {
        toast(`${action === "apply" || action === "apply-branch" ? "应用" : action === "revert" ? "撤销" : "发布"}失败：` + error.message);
      }
    })();
    return;
  }
  const patchButton = event.target.closest("[data-project-patch]");
  if (patchButton) {
    const trace = shownTrace();
    const patch = trace?.project?.patch;
    if (!patch) return;
    const url = URL.createObjectURL(new Blob([patch], { type: "text/x-diff;charset=utf-8" }));
    const link = document.createElement("a");
    link.href = url;
    link.download = "changes.patch";
    link.click();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
    return;
  }
  const projectFile = event.target.closest("[data-project-file]");
  if (projectFile) {
    const scope = projectFile.closest("[data-work-pane], .project-result");
    const preview = scope?.querySelector("[data-project-file-content]");
    const owner = projectFile.closest("[data-project-result], [data-project-work]");
    const taskId = owner?.dataset.projectResult || owner?.dataset.projectWork || "";
    const runId = taskId.startsWith("task-") ? taskId.slice(5) : projectRunId(shownTrace());
    if (!runId || !preview) return;
    const path = projectFile.dataset.projectFile;
    scope.querySelectorAll("[data-project-file]").forEach(button => button.classList.toggle("selected", button === projectFile));
    preview.hidden = false;
    preview.dataset.file = path;
    preview.textContent = "读取文件中…";
    try {
      const response = await fetch(`/api/runs/${encodeURIComponent(runId)}/workspace/${encodeURIComponent(path)}`, { cache: "no-store" });
      const data = await response.json();
      if (!response.ok) throw new Error(data.error || `HTTP ${response.status}`);
      if (preview.dataset.file === path) preview.textContent = `${path}\n\n${data.content || ""}`;
    } catch (error) { if (preview.dataset.file === path) preview.textContent = `读取失败：${error.message}`; }
    return;
  }
}

function bindMainInteractions() {
  const mainInteractionRoot = document.getElementById("main");
  mainInteractionRoot.addEventListener("click", async event => {
    // 只记录真实点击；默认 open 触发的原生 toggle 事件不能冒充用户操作。
    const planHead = event.target.closest(".th-plan-head");
    if (planHead && !event.target.closest("button")) {
      const plan = planHead.closest('[data-thread-item="plan"]');
      if (plan) plan.dataset.user = "1";
    }
    const processToggle = event.target.closest("[data-process-toggle]");
    if (processToggle) {
      const thread = document.getElementById("thread");
      if (!thread) return;
      const hidden = thread.classList.toggle("hide-tools");
      thread.dataset.processTouched = "1";
      processToggle.setAttribute("aria-expanded", String(!hidden));
      return;
    }
    const workTab = event.target.closest("[data-work-tab]");
    if (workTab) {
      const tab = workTab.dataset.workTab;
      if (tab === "activity") {
        setProjectTab("activity");
        closeRailPanel();
      } else {
        openProjectRail(tab);
      }
      return;
    }
    const railOpenButton = event.target.closest("[data-rail-open]");
    if (railOpenButton) {
      closeProjectRail();
      setChromeState({ rail: true });
      const trace = shownTrace();
      if (trace) renderRail(trace, store.check || {});
      return;
    }
    const railCloseButton = event.target.closest("[data-rail-close]");
    if (railCloseButton) { closeRailPanel(); return; }
    const copy = event.target.closest("[data-copy]");
    if (copy) {
      const ok = await copyText(copy.dataset.copy);
      toast(ok ? "哈希已复制" : "复制失败");
      return;
    }
    const qAct = event.target.closest("[data-q-act]");
    if (qAct) { handleQueueAction(qAct); return; }
    const intakeChoice = event.target.closest("[data-intake-choice]");
    if (intakeChoice) {
      intakeChoose(intakeChoice.dataset.intakeField, intakeChoice.dataset.intakeValue, intakeChoice.dataset.intakeLabel || "");
      return;
    }
    if (event.target.closest("[data-intake-start]")) { startIntakeRun(); return; }
    if (event.target.closest("[data-intake-back]")) { intakeBack(); return; }
    if (event.target.closest("[data-intake-cancel]")) { closeIntake(true); return; }
    if (event.target.closest("[data-intake-open]")) { startIntake(""); return; }
    const reviewChoice = event.target.closest("[data-review-decision]");
    if (reviewChoice) {
      const panel = reviewChoice.closest("[data-review-panel]");
      if (panel) chooseReviewDecision(panel.dataset.reviewRun, reviewChoice.dataset.reviewDecision);
      return;
    }
    if (event.target.closest("[data-review-submit]")) {
      const panel = event.target.closest("[data-review-panel]");
      if (panel) submitReview(panel.dataset.reviewRun);
      return;
    }
    const reviewAppend = event.target.closest("[data-review-append]");
    if (reviewAppend) {
      const panel = reviewAppend.closest("[data-review-panel]");
      if (panel) startAppendReview(panel.dataset.reviewRun);
      return;
    }
    const reviewApply = event.target.closest("[data-review-apply]");
    if (reviewApply) {
      const runId = reviewRunId();
      if (runId) applyReviewSuggestion(runId, reviewApply.dataset.reviewApply, reviewApply.dataset.reviewApplyReason || "");
      return;
    }
    const ledDel = event.target.closest("[data-led-del]");
    if (ledDel) {
      const id = ledDel.dataset.ledDel;
      if (ledgerConfirmId !== id) { ledgerConfirmId = id; renderLedger(); }
      else { ledgerConfirmId = null; deleteRun(id); }
      return;
    }
    const lineageJump = event.target.closest("[data-led-row-jump]");
    if (lineageJump) { selectRun(lineageJump.dataset.ledRowJump); return; }
    const ledRow = event.target.closest("[data-led-row]");
    if (ledRow && !event.target.closest("[data-led-del]")) { selectRun(ledRow.dataset.ledRow); return; }
    const originChip = event.target.closest("[data-origin-thread]");
    if (originChip) {
      const threadId = originChip.dataset.originThread;
      if (threadId) { openChat(threadId); }
      return;
    }
    const threadToggle = event.target.closest("[data-thread-toggle]");
    if (threadToggle) {
      const item = threadToggle.closest(".th-item");
      if (item) {
        const open = item.dataset.open !== "true";
        item.dataset.open = String(open);
        item.dataset.user = "1";
        item.classList.toggle("open", open);
        threadToggle.setAttribute("aria-expanded", String(open));
        return;
      }
    }
    const questionOption = event.target.closest("[data-question-option]");
    if (questionOption) {
      const card = questionOption.closest(".th-approval.question");
      if (card) {
        const input = card.querySelector("[data-question-input]");
        const value = questionOption.dataset.questionOption || "";
        if (input && !input.disabled) {
          input.value = value;
          input.focus();
        }
        card.querySelectorAll("[data-question-option]").forEach(option => {
          option.setAttribute("aria-pressed", String(option === questionOption));
        });
      }
      return;
    }
    const questionSubmit = event.target.closest("[data-question-submit]");
    if (questionSubmit) { answerQuestion(false); return; }
    const questionSkip = event.target.closest("[data-question-skip]");
    if (questionSkip) { answerQuestion(true); return; }
    const decision = event.target.closest("[data-decision]");
    if (decision) {
      const choice = decision.dataset.decision;
      decideApproval(choice !== "deny", choice === "allow-remember");
      return;
    }
    const planEdit = event.target.closest("[data-plan-edit]");
    if (planEdit) {
      event.preventDefault();
      event.stopPropagation();
      const s = activeSession();
      if (!s) return;
      s.planEditing = !s.planEditing;
      s.planConfirm = null;
      paintPlan();
      return;
    }
    const planAction = event.target.closest("[data-plan-action]");
    const planSession = activeSession();
    if (planAction && planSession) {
      const action = planAction.dataset.planAction;
      if (action === "cancel") {
        planSession.planConfirm = null;
        paintPlan();
      } else if (action === "skip") {
        planSession.planConfirm = planAction.dataset.todo;
        planSession.planEditing = true;
        paintPlan();
      } else if (action === "skip-confirm") {
        queuePlan("skip", planAction.dataset.todo);
      } else if (action === "promote") {
        queuePlan("promote", planAction.dataset.todo);
      }
      return;
    }
    const budgetEdit = event.target.closest("[data-budget-edit]");
    if (budgetEdit) {
      const s = activeSession();
      if (!s) return;
      s.budgetEditing = !s.budgetEditing;
      paintBudget();
      return;
    }
    const budgetCancel = event.target.closest("[data-budget-cancel]");
    if (budgetCancel) {
      const s = activeSession();
      if (!s) return;
      s.budgetEditing = false;
      paintBudget();
      return;
    }
    if (event.target.closest("[data-budget-apply]")) { queueBudget(); return; }
    if (event.target.closest("[data-resume-apply]")) { resumeRun(); return; }
    const recoverStart = event.target.closest("[data-run-recover]");
    if (recoverStart) {
      const box = recoverStart.closest("[data-recover-box]");
      const confirm = box && box.querySelector("[data-recover-confirm]");
      if (confirm) { confirm.hidden = false; recoverStart.disabled = true; }
      return;
    }
    const recoverCancel = event.target.closest("[data-recover-cancel]");
    if (recoverCancel) {
      const box = recoverCancel.closest("[data-recover-box]");
      if (box) {
        const confirm = box.querySelector("[data-recover-confirm]");
        const start = box.querySelector("[data-run-recover]");
        if (confirm) confirm.hidden = true;
        if (start) start.disabled = false;
      }
      return;
    }
    if (event.target.closest("[data-recover-apply]")) { recoverUnknownRun(); return; }
    const resumeCancel = event.target.closest("[data-resume-cancel]");
    if (resumeCancel) {
      const form = resumeCancel.closest(".resume-form");
      if (form) form.remove();
      return;
    }
    const button = event.target.closest("[data-act]");
    if (!button) return;
    if (button.dataset.act === "retry") retryCurrent();
    else if (button.dataset.act === "diag") copyDiagnostics();
    else if (button.dataset.act === "report") openReport();
    else if (button.dataset.act === "resume") openResumeForm();
  });
  document.getElementById("main").addEventListener("input", event => {
    const questionInput = event.target.closest("[data-question-input]");
    if (questionInput) {
      const card = questionInput.closest(".th-approval.question");
      if (card) {
        const value = questionInput.value.trim();
        card.querySelectorAll("[data-question-option]").forEach(option => {
          option.setAttribute("aria-pressed", String(option.dataset.questionOption === value));
        });
      }
      return;
    }
    const input = event.target.closest("[data-review-reason]");
    if (!input) return;
    const panel = input.closest("[data-review-panel]");
    if (panel) syncReviewDraft(panel.dataset.reviewRun, panel, input);
  });
  const main = document.getElementById("main");
  const queueSlot = document.getElementById("queued-slot");
  let queueDragId = null;

  function clearQueueDragMarks() {
    if (!queueSlot) return;
    queueSlot.querySelectorAll(".q-item.dragging, .q-item.drop-before, .q-item.drop-after")
      .forEach(item => item.classList.remove("dragging", "drop-before", "drop-after"));
  }

  if (queueSlot) {
    queueSlot.addEventListener("dragstart", event => {
      const item = event.target.closest && event.target.closest(".q-item[draggable='true']");
      if (!item || !event.dataTransfer) return;
      queueDragId = item.dataset.mid || null;
      if (!queueDragId) return;
      event.dataTransfer.effectAllowed = "move";
      event.dataTransfer.setData("text/plain", queueDragId);
      item.classList.add("dragging");
    });
    queueSlot.addEventListener("dragover", event => {
      if (!queueDragId) return;
      const item = event.target.closest && event.target.closest(".q-item[data-mid]");
      if (!item) return;
      event.preventDefault();
      if (event.dataTransfer) event.dataTransfer.dropEffect = "move";
      clearQueueDragMarks();
      const rect = item.getBoundingClientRect();
      item.classList.add(event.clientY > rect.top + rect.height / 2 ? "drop-after" : "drop-before");
    });
    queueSlot.addEventListener("drop", event => {
      if (!queueDragId) return;
      const item = event.target.closest && event.target.closest(".q-item[data-mid]");
      event.preventDefault();
      event.stopPropagation();
      const draggedId = queueDragId;
      const rect = item ? item.getBoundingClientRect() : null;
      const after = !!(rect && event.clientY > rect.top + rect.height / 2);
      const s = activeSession();
      const dragged = s && (s.queuedMsgs || []).find(m => m.id === draggedId);
      const toIndex = item ? queueDropIndex(s ? s.queuedMsgs : [], draggedId, item.dataset.mid, after) : null;
      queueDragId = null;
      clearQueueDragMarks();
      if (dragged && Number.isInteger(toIndex)) reorderQueuedTo(s, dragged, toIndex);
    });
    queueSlot.addEventListener("dragend", () => {
      queueDragId = null;
      clearQueueDragMarks();
    });
  }

  main.addEventListener("keydown", event => {
    const qItem = event.target.closest && event.target.closest(".q-item[data-mid]");
    if (qItem && event.altKey && !event.target.closest(".q-edit")
      && (event.key === "ArrowUp" || event.key === "ArrowDown")) {
      const s = activeSession();
      const msg = s && (s.queuedMsgs || []).find(m => m.id === qItem.dataset.mid);
      if (msg) {
        event.preventDefault();
        event.stopPropagation();
        reorderQueued(s, msg, event.key === "ArrowUp" ? -1 : 1);
      }
      return;
    }
    const action = commitCancelAction(event); // 判定在 core/keyboard.js（Node 可测）
    if (action !== "commit" && action !== "cancel") return;
    const input = event.target.closest(".q-edit");
    if (!input) return;
    const item = input.closest("[data-mid]");
    const s = activeSession();
    if (!s || !item) return;
    const msg = (s.queuedMsgs || []).find(m => m.id === item.dataset.mid);
    if (!msg) return;
    if (action === "commit") { event.preventDefault(); saveQueueEdit(s, msg); }
    else if (action === "cancel") { event.preventDefault(); s.queueEditingId = null; paintQueuedMsgs(); }
  });
}

function bindShell() {
  const app = document.getElementById("app");
  setChromeState({ rail: railOpen });
  bindWorkspaceNavigation({ openPalette, setMobileNavigation });
  setMobileNavigation(false);
  let mobileNavigation = innerWidth <= 900;
  let dockedRail = innerWidth > 1180;
  window.addEventListener("resize", () => {
    const mobile = innerWidth <= 900;
    if (mobile !== mobileNavigation) {
      mobileNavigation = mobile;
      setMobileNavigation(false);
    }
    const nextDockedRail = innerWidth > 1180;
    if (dockedRail && !nextDockedRail && railOpen
        && document.getElementById("task-rail")?.dataset.railMode === "channel") {
      closeRailPanel();
    }
    dockedRail = nextDockedRail;
    if (railOpen) setChromeState({ rail: true });
  });
  bindLatestScroll();
  document.getElementById("sidebar-toggle").addEventListener("click", () => {
    if (innerWidth <= 900) setMobileNavigation(false);
    else setChromeState({ sidebar: !app.classList.contains("side-collapsed") });
  });
  document.querySelector(".sidebar").addEventListener("click", event => {
    if (innerWidth <= 900 && event.target.closest("[data-run], [data-chat-id], [data-open], #new-run")) {
      setMobileNavigation(false);
    }
  });
  const userBtn = document.getElementById("user-btn");
  const footMenu = document.getElementById("foot-menu");
  userBtn.addEventListener("click", event => {
    event.stopPropagation();
    const open = footMenu.hidden;
    footMenu.hidden = !open;
    userBtn.setAttribute("aria-expanded", open ? "true" : "false");
  });
  footMenu.addEventListener("click", event => event.stopPropagation());
  document.getElementById("foot-settings").addEventListener("click", () => {
    footMenu.hidden = true;
    userBtn.setAttribute("aria-expanded", "false");
    toggleSettingsPage();
  });
  document.getElementById("foot-github").addEventListener("click", () => {
    window.open("https://github.com/Anhao1314/FixAccept", "_blank", "noopener");
    footMenu.hidden = true;
  });
  document.getElementById("rail-toggle").addEventListener("click", () => {
    if (railOpen) closeRailPanel(); else setChromeState({ rail: true });
  });
  /* 夜间模式切换：翻 html[data-theme]，localStorage 持久化，图标随态。 */
  const themeToggle = document.getElementById("theme-toggle");
  const themeIconSync = () => {
    const dark = document.documentElement.dataset.theme === "dark";
    document.getElementById("theme-icon-moon").hidden = dark;
    document.getElementById("theme-icon-sun").hidden = !dark;
    themeToggle.title = dark ? "切换日间模式" : "切换夜间模式";
    themeToggle.setAttribute("aria-label", themeToggle.title);
    themeToggle.setAttribute("aria-pressed", String(dark));
  };
  themeIconSync();
  themeToggle.addEventListener("click", () => {
    const root = document.documentElement;
    const dark = root.dataset.theme === "dark" ? "" : "dark";
    if (dark) root.dataset.theme = dark; else delete root.dataset.theme;
    try { localStorage.setItem("fcode-theme", dark ? "dark" : "light"); } catch { /* 私密模式忽略 */ }
    themeIconSync();
  });
  document.querySelectorAll("[data-rail-open]").forEach(button => {
    button.addEventListener("click", () => {
      closeProjectRail();
      setChromeState({ rail: true });
      const trace = shownTrace();
      if (trace) renderRail(trace, store.check || {});
    });
  });
  document.querySelectorAll("[data-rail-close]").forEach(button => {
    button.addEventListener("click", () => closeRailPanel());
  });

  document.addEventListener("dragenter", e => e.preventDefault());
  document.addEventListener("dragover", e => e.preventDefault());
  document.addEventListener("drop", e => {
    e.preventDefault();
    const file = e.dataTransfer && e.dataTransfer.files[0];
    if (file) fromFile(file);
  });

  document.addEventListener("keydown", e => {
    const mod = e.metaKey || e.ctrlKey;
    const s = activeSession();
    if (e.key === "Tab" && railOpen && innerWidth <= 1180 && document.getElementById("palette").hidden) {
      const rail = document.getElementById("task-rail");
      const focusable = [...rail.querySelectorAll("button, a[href], input, select, textarea, [tabindex]:not([tabindex='-1'])")]
        .filter(element => !element.disabled && element.getClientRects().length);
      const first = focusable[0];
      const last = focusable[focusable.length - 1];
      const active = document.activeElement;
      if (first && (!rail.contains(active) || (e.shiftKey && active === first) || (!e.shiftKey && active === last))) {
        e.preventDefault();
        (e.shiftKey && rail.contains(active) ? last : first).focus();
        return;
      }
    }
    if (mod && e.key.toLowerCase() === "k") { e.preventDefault(); togglePalette(); return; }
    if (mod && e.key.toLowerCase() === "n") {
      // 主行动随区换内容（Kimi 式分区按钮槽）：Work=新聊天线程，
      // Governance=治理台新会话。分区即语义，不另设第二快捷键。
      e.preventDefault();
      if (document.body.dataset.zone === "gov") newGovDialog(); else newChat();
      return;
    }
    if (mod && e.key === ",") { e.preventDefault(); toggleSettingsPage(); return; }
    // ⌘1/⌘2 的工作/对话切换随 pane-work 一起退役——侧栏只剩一套列表。
    if (mod && e.key.toLowerCase() === "b") {
      e.preventDefault();
      const shell = document.getElementById("app");
      setChromeState({ sidebar: !shell.classList.contains("side-collapsed") });
      return;
    }
    if (mod && e.key === ".") { e.preventDefault(); if (chat.active && chat.streaming) { stopChat(); return; } if (govComposerActive() && govChat.streaming) { stopGovChat(); return; } if (s && s.running) stopRun(); return; }
    if (mod && s && s.pending && !s.deciding && (e.key === "Enter" || e.key === "Backspace" || e.key === "Delete")) {
      const palette = document.getElementById("palette");
      if (palette && !palette.hidden) return;
      e.preventDefault();
      decideApproval(e.key === "Enter");
      return;
    }
    const typing = e.target && /INPUT|TEXTAREA/.test(e.target.tagName);
    if (!typing && !mod && (e.key === "ArrowDown" || e.key === "ArrowUp")) {
      const rows = [...document.querySelectorAll(".run-row")];
      if (rows.length) {
        e.preventDefault();
        const index = rows.indexOf(document.activeElement);
        const step = e.key === "ArrowDown" ? 1 : -1;
        const next = index === -1 ? 0 : Math.max(0, Math.min(rows.length - 1, index + step));
        rows[next].focus();
        return;
      }
    }
    if (!typing && !mod && e.key === "/") {
      // Kimi 的侧栏没有搜索框：搜索一律走命令面板（⌘K / "/"）
      e.preventDefault();
      openPalette();
      return;
    }
    if (!typing && s && s.pending && !s.deciding && (e.key === "1" || e.key === "2" || e.key === "3")) {
      const overlay = ["palette", "report-layer"].some(id => {
        const el = document.getElementById(id);
        return el && !el.hidden;
      });
      if (!overlay) {
        e.preventDefault();
        // 数字键直选：等于点击对应档位按钮；先给焦点环，再提交决定
        const choice = e.key === "1" ? "allow" : e.key === "2" ? "allow-remember" : "deny";
        const button = document.querySelector(`.th-approval [data-decision="${choice}"]`)
          || document.querySelector(`[data-decision="${choice}"]`);
        if (button) {
          button.classList.add("kb-selected");
          button.focus();
          decideApproval(e.key !== "3", e.key === "2");
        }
        return;
      }
    }
    if (e.key === "Escape") {
      if (e.isComposing || e.keyCode === 229) return;
      if (app.classList.contains("mobile-nav-open")) { setMobileNavigation(false); return; }
      const reportLayer = document.getElementById("report-layer");
      if (reportLayer && !reportLayer.hidden) { closeReport(); return; }
      const palette = document.getElementById("palette");
      if (palette && !palette.hidden) { closePalette(); return; }
      const footMenu = document.getElementById("foot-menu");
      if (footMenu && !footMenu.hidden) {
        footMenu.hidden = true;
        document.getElementById("user-btn")?.setAttribute("aria-expanded", "false");
        return;
      }
      const menu = document.getElementById("tpl-menu");
      if (menu && !menu.hidden) { menu.hidden = true; return; }
      const approval = document.getElementById("approval-menu");
      if (approval && !approval.hidden) {
        approval.hidden = true;
        document.getElementById("approval-btn")?.setAttribute("aria-expanded", "false");
        document.getElementById("approval-btn")?.focus({ preventScroll: true });
        return;
      }
      const modelMenus = ["chat-model-menu", "work-model-menu"]
        .map(id => document.getElementById(id)).filter(menu => menu && !menu.hidden);
      if (modelMenus.length) { modelMenus.forEach(menu => { menu.hidden = true; }); document.getElementById("model-btn")?.focus({ preventScroll: true }); return; }
      if (workspaceMention.open) { closeWorkspaceMention(); return; }
      const addMenu = document.getElementById("composer-add-menu");
      if (addMenu && !addMenu.hidden) { closeAddMenu(); return; }
      if (attach.open) { closeAttachDetail(attach.fromMenu); return; }
      if (settingsOpen) { closeSettingsPage(true); return; }
      if (innerWidth <= 1180 && railOpen) closeRailPanel();
      return;
    }
    if (typing || mod) return;
    if (e.key === "r") replay();
  });

  setInterval(() => {
    for (const timer of document.querySelectorAll(".fc-clock[data-live-since]")) {
      const label = `已用 ${Math.max(0, Math.floor((Date.now() - Number(timer.dataset.liveSince)) / 1000))} 秒`;
      if (timer.textContent !== label) timer.textContent = label;
    }
    const el = document.querySelector("[data-countdown]");
    const s = activeSession();
    if (!el || !s || !s.pendingDeadline) return;
    const left = (s.pendingDeadline - Date.now()) / 1000;
    el.textContent = left > 0 ? fmtCountdown(left) : "已到时限 · 等待 Runtime 拒绝";
  }, 500);
}

function replay() {
  if (intake.active) closeIntake(false);
  if (settingsOpen) closeSettingsPage(false);
  const key = store.key;
  if (key && key.startsWith("run:")) return; // run records are immutable
  if (key) { cache.delete(key); select(key, labelOf(key)); }
  else {
    const trace = shownTrace();
    if (trace) render(trace, "trace");
  }
}

async function fromFile(file) {
  const ticket = viewGate.begin();
  try {
    if (intake.active) closeIntake(false);
    if (settingsOpen) closeSettingsPage(false);
    ledgerOpen = false;
    const trace = JSON.parse(await file.text());
    if (!ticket.isCurrent()) return;
    if (activeSession()) detachLive();
    store.key = null;
    renderNav();
    await render(trace, file.name);
  } catch (error) {
    if (!ticket.isCurrent()) return;
    renderMain(`<div class="empty">无法解析 ${esc(file.name)}：${esc(error.message)}</div>`, { mode: "error" });
  }
}

/* 像素伙伴的“实时”部分：眼睛朝指针轻微偏移。CSS 负责各状态动作；
   系统开启 reduced-motion 时这里也不绑定指针。 */
function bindAvatarMotion() {
  if (window.matchMedia?.("(prefers-reduced-motion: reduce)").matches) return;
  let frame = 0;
  let lastX = 0;
  let lastY = 0;
  const paint = () => {
    frame = 0;
    for (const avatar of document.querySelectorAll(".ai-avatar[data-live]")) {
      const rect = avatar.getBoundingClientRect();
      if (!rect.width) continue;
      const dx = Math.max(-1, Math.min(1, (lastX - (rect.left + rect.width / 2)) / 160));
      const dy = Math.max(-1, Math.min(1, (lastY - (rect.top + rect.height / 2)) / 160));
      avatar.style.setProperty("--look-x", `${(dx * 2.2).toFixed(2)}px`);
      avatar.style.setProperty("--look-y", `${(dy * 1.6).toFixed(2)}px`);
    }
  };
  window.addEventListener("pointermove", event => {
    lastX = event.clientX;
    lastY = event.clientY;
    if (!frame) frame = requestAnimationFrame(paint);
  }, { passive: true });
  document.addEventListener("mouseleave", () => {
    for (const avatar of document.querySelectorAll(".ai-avatar[data-live]")) {
      avatar.style.setProperty("--look-x", "0px");
      avatar.style.setProperty("--look-y", "0px");
    }
  });
}

document.addEventListener("DOMContentLoaded", async () => {
  mountSidebarShell();   // 拖宽 / 滚动遮罩 / 跑马灯（原底部 IIFE，P2 抽离）
  bind();
  bindAvatarMotion();
  renderNav();
  // await：?run= 直链要在 health/runHistory 就绪后才能判定运行状态
  await initLive();
  await loadChatThreads();
  loadChatModels();
  await loadProjects();
  const params = new URLSearchParams(location.search);
  const runParam = params.get("run");
  const param = params.get("trace");
  // #/audit 深链优先:审计面自成一体,不依赖 runHistory 就绪。
  if (auditHashTarget(location.hash) !== null) {
    renderMode("audit");
    document.body.dataset.booted = "1";
    return;
  }
  if (runParam) {
    // 运行直链：运行中 → 接入 SSE；已结束 → 拉 trace 回放。
    // selectRun 需要 runHistory 判定状态，先等一次运行列表。
    const ticket = viewGate.begin();
    renderMain(`<div class="empty">加载运行 ${esc(runParam)}…</div>`, { mode: "loading" });
    refreshRuns().then(() => {
      if (ticket.isCurrent()) selectRun(runParam);
    }).catch(() => {
      if (!ticket.isCurrent()) return;
      renderMain(`<div class="empty">无法加载运行 ${esc(runParam)}：运行不存在或已删除</div>`, { mode: "error" });
    });
  } else if (param) {
    // 深链只放行两种 trace 形态：API 路由与 runs 目录静态名。
    // 其它路径（包括 //host、/api/...）一律拒绝，不给"同源任意读"留门。
    const traceOk = /^\/?runs\/[A-Za-z0-9._-]+\/trace\.json$/.test(param)
      || /^\/api\/runs\/[A-Za-z0-9._-]+\/trace$/.test(param);
    if (!traceOk) {
      renderMain(`<div class="empty">无法加载 trace ${esc(param)}：路径不合法</div>`, { mode: "error" });
      document.body.dataset.booted = "1";
      return;
    }
    const ticket = viewGate.begin();
    fetch(param, { cache: "no-store" })
      .then(r => r.ok ? r.json() : Promise.reject(new Error(`HTTP ${r.status}`)))
      .then(trace => {
        if (!ticket.isCurrent()) return;
        render(trace, param.split("/").pop());
      })
      .catch(error => {
        if (!ticket.isCurrent()) return;
        renderMain(`<div class="empty">无法加载 ${esc(param)}：${esc(error.message)}</div>`, { mode: "error" });
      });
  } else {
    // Work 是默认落地页：项目/运行工作台先回答“现在有什么在跑”。
    // Chat 仍是独立入口（侧栏「新对话」/对话列表），不再占用首屏。
    renderMode("work");
  }
  // boot 完成标记：以上 await（initLive/loadChatThreads）之后的首页渲染是
  // 视图定稿点——在此之前进入的任何视图都会被这里的 Work 首页打回。
  // E2E（与外部集成）用它判定"可以开始交互"。
  document.body.dataset.booted = "1";
});

/* #/audit 深链的统一入口:chat 完成卡片的链接、地址栏直达、前进后退都走这里。
   合并后只有一个审计台 view；选包仍走 govWork/loadGovAuditBundle。 */
window.addEventListener("hashchange", () => {
  const target = auditHashTarget(location.hash);
  if (target === null) return;
  if (store.mode !== "audit") { renderMode("audit"); return; }
  if (!target) return;
  if (govWork.dir === target) return;
  openGovRecord(target);
});

