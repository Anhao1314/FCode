/* The execution card: a proposal inside the thread, then its run's progress.
 *
 * Two pure renderers and one projection. Everything the card shows is either
 * the message's own proposal (as the operator may have edited it) or a fact
 * read off the run's trace — nothing is inferred. Nothing here can start
 * work: only the confirmation endpoint does, and only from a click on
 * [data-run-start].
 */

import { esc, num } from "./format.js";
import { fileMark } from "./conversation.js";
import { chatVisibleText, renderMarkdown } from "./chat-format.js";
import { messageDisplayLimit, displayText } from "./render-budget.js";
import { artifactPathFilter } from "./artifact-paths.js";
import { previewButton } from "./preview-target.js";
import { goalStatusHtml, legacyVideo } from "./goal-status.js";

export const RUN_MODES = [
  ["script", "脚本", "在工作区写并运行文件"],
  ["open", "自主", "按目标由模型规划步骤并交付"],
  ["research", "研究", "抓取指定来源并整理结论"],
];

export const APPROVAL_LABELS = {
  off: "不询问",
  consequential: "关键步骤前询问",
  all: "每次工具调用都询问",
};

export function modeLabel(mode) {
  const found = RUN_MODES.find(([key]) => key === mode);
  return found ? found[1] : RUN_MODES[0][1];
}

export const DELIVERY_VIEW_VERSION = "fcode.delivery/v1";
export const DELIVERED_WRITE_NOTE = "已写入 · 未声明质量验证";
const RECOMPUTED_VERIFICATION_KINDS = new Set([
  "file-state-recomputed", "git-history-recomputed", "command-result-recomputed",
]);

function cleanPath(value) {
  return String(value ?? "").trim().replace(/\\/g, "/").replace(/^(?:\.\/)+/, "");
}

function numeric(value) {
  return typeof value === "number" && Number.isFinite(value) && value >= 0 ? value : null;
}

function latestField(list, key) {
  if (!Array.isArray(list)) return "";
  for (let index = list.length - 1; index >= 0; index -= 1) {
    const value = list[index]?.[key];
    if (value !== undefined && value !== null && value !== "") return value;
  }
  return "";
}

function latestNumber(list, key) {
  if (!Array.isArray(list)) return null;
  for (let index = list.length - 1; index >= 0; index -= 1) {
    const value = numeric(list[index]?.[key]);
    if (value !== null) return value;
  }
  return null;
}

export function hasDeliveryView(delivery) {
  return !!delivery && typeof delivery === "object"
    && delivery.version === DELIVERY_VIEW_VERSION
    && Array.isArray(delivery.items);
}

/* Official fcode.delivery/v1 items are the first source of truth. The
   frontend only narrows their claims; it never upgrades a state on its own. */
function deliveryViewItems(delivery, keep) {
  if (!hasDeliveryView(delivery)) return null;
  const items = [];
  for (const raw of delivery.items) {
    if (!raw || typeof raw !== "object" || typeof raw.path !== "string" || !raw.path) continue;
    const path = cleanPath(raw.path);
    if (!path || (keep && !keep({ ...raw, path }))) continue;
    const expected = raw.expected && typeof raw.expected === "object" ? raw.expected : {};
    const observed = raw.observed && typeof raw.observed === "object" ? raw.observed : null;
    const fileState = raw.file_state && typeof raw.file_state === "object" ? raw.file_state : null;
    const verification = raw.verification && typeof raw.verification === "object" ? raw.verification : {};
    const history = Array.isArray(raw.history) ? raw.history : [];
    const evidence = Array.isArray(raw.evidence) ? raw.evidence : [];
    let state = String(raw.state || "written");
    if (expected.source === "conflict") state = "conflict";
    else if (observed && observed.exists === false) state = "deleted";
    else if (observed && observed.matches === false) state = "changed";
    else if (state === "verified" && ((fileState && fileState.verified === false)
      || verification.verified === false)) state = "unverified";
    const bytes = numeric(expected.bytes) ?? numeric(observed?.bytes)
      ?? latestNumber(history, "bytes") ?? latestNumber(evidence, "bytes");
    const commit = String(expected.commit || latestField(history, "commit")
      || latestField(evidence, "commit") || "");
    const sha256 = String(expected.sha256 || observed?.sha256
      || latestField(history, "sha256") || latestField(evidence, "sha256") || "");
    const openable = !["missing", "deleted"].includes(state)
      && !(observed && observed.exists === false);
    items.push({
      path, bytes, sha256, commit, state,
      verificationKind: String(verification.kind || ""),
      verificationSource: String(verification.source || expected.source || ""),
      verification, fileState, expected, observed, evidence, history,
      versions: history.length
        ? history.map(entry => ({
          sha256: String(entry?.sha256 || ""), bytes: numeric(entry?.bytes),
          commit: String(entry?.commit || ""), source: String(entry?.source || ""),
          tool: String(entry?.tool || ""), round: entry?.round ?? null,
          sequence: entry?.eventSequence ?? null,
        }))
        : [{ sha256, bytes, commit, source: String(expected.source || "delivery"), tool: "", round: null, sequence: null }],
      conflict: state === "conflict",
      role: String(raw.role || ""),
      kind: String(raw.kind || ""),
      required: !!raw.required,
      deliverableId: String(raw.deliverableId || ""),
      preview: raw.preview && typeof raw.preview === "object" ? raw.preview : {},
      status: String(raw.role || ""),
      source: "delivery-view",
      openable,
      verified: state === "verified",
    });
  }
  return items;
}

function resultVerification(result, path, status) {
  const terminalOk = !status || status === "succeeded";
  if (!terminalOk) return { state: "written", verificationKind: "none", verificationSource: "result" };
  const quality = result?.quality && typeof result.quality === "object" ? result.quality : null;
  const primary = cleanPath(result?.artifact?.path || result?.path || "");
  if (quality) {
    if (quality.status === "pass" && path && path === primary) {
      return { state: "verified", verificationKind: "motion-quality", verificationSource: "capability" };
    }
    if (path && path === primary && ["fail", "unverified"].includes(String(quality.status || ""))) {
      return { state: "unverified", verificationKind: "motion-quality", verificationSource: "capability" };
    }
    return { state: "written", verificationKind: "none", verificationSource: "capability" };
  }
  const marker = String(result?.verification || result?.file_state || "");
  const verified = result?.verified === true
    || (result?.verified !== false && RECOMPUTED_VERIFICATION_KINDS.has(marker));
  if (verified) {
    return {
      state: "verified",
      verificationKind: RECOMPUTED_VERIFICATION_KINDS.has(marker) ? marker : "file-state-recomputed",
      verificationSource: "result",
    };
  }
  return { state: "written", verificationKind: "none", verificationSource: "result" };
}

function resultFacts(result, { status = "", includeDirectResult = true } = {}) {
  if (!result || typeof result !== "object") return [];
  const facts = [];
  const rows = Array.isArray(result.results)
    ? result.results.filter(row => row && typeof row === "object")
    : [];
  const addResult = (row, fallbackPath = "") => {
    const path = cleanPath(row.path || fallbackPath);
    if (!path) return;
    const verification = resultVerification(result, path, status);
    facts.push({
      path,
      bytes: row.bytes,
      sha256: row.sha256_after || row.sha256 || "",
      commit: row.commit || "",
      status: "文件",
      source: "result",
      tool: "",
      round: null,
      sequence: null,
      ...verification,
    });
  };
  const goal = result.goal && typeof result.goal === "object" ? result.goal : null;
  if (goal) {
    const verifiedItems = [
      ...(Array.isArray(goal.verified) ? goal.verified : []),
      ...(Array.isArray(goal.required) ? goal.required : []),
    ];
    for (const item of verifiedItems) {
      if (!item || typeof item !== "object") continue;
      const evidence = item.evidence && typeof item.evidence === "object" ? item.evidence : {};
      const path = cleanPath(evidence.path || item.path);
      if (!path) continue;
      const historicVideo = legacyVideo(item);
      const verified = status === "succeeded" && result.verified !== false
        && item.status === "verified" && !historicVideo;
      const delegated = item.status === "delegated";
      const explicitMiss = status === "succeeded" && ["missing", "unverified"].includes(String(item.status || ""));
      facts.push({
        path,
        bytes: evidence.bytes ?? item.bytes,
        sha256: evidence.sha256 || item.sha256 || "",
        commit: evidence.commit || item.commit || "",
        status: String(item.kind || item.label || "交付物"),
        source: "goal",
        tool: "",
        round: null,
        sequence: null,
        state: verified ? "verified" : (delegated ? "delegated" : (explicitMiss ? "unverified" : "written")),
        verificationKind: historicVideo ? "legacy-video-header" : (verified ? "goal" : "none"),
        verificationSource: verified ? "goal" : "",
      });
    }
    for (const item of Array.isArray(goal.artifacts) ? goal.artifacts : []) {
      if (!item || typeof item !== "object" || !item.path) continue;
      facts.push({
        path: item.path,
        bytes: item.bytes,
        sha256: item.sha256 || "",
        commit: item.commit || "",
        status: String(item.kind || "文件"),
        source: "goal-inventory",
        tool: "",
        round: null,
        sequence: null,
        state: "written",
        verificationKind: "none",
        verificationSource: "",
      });
    }
  }
  if (rows.length) {
    for (const row of rows) addResult(row);
  } else if (includeDirectResult && result.path) {
    addResult(result);
  }
  if (result.artifact && typeof result.artifact === "object" && result.artifact.path) {
    addResult(result.artifact);
  }
  return facts;
}

function observationFacts(observation, meta = {}) {
  if (!observation || typeof observation !== "object") return [];
  const facts = [];
  const tool = String(observation.tool || "");
  const result = observation.result && typeof observation.result === "object" ? observation.result : {};
  const args = observation.arguments && typeof observation.arguments === "object" ? observation.arguments : {};
  if (["write_file", "edit_file"].includes(tool)) {
    const rows = Array.isArray(result.results) ? result.results : [result];
    for (const row of rows) {
      if (!row || typeof row !== "object") continue;
      if ((row.changed ?? result.changed) === false) continue;
      const path = cleanPath(row.path || args.path);
      if (!path) continue;
      facts.push({
        path,
        bytes: row.bytes ?? result.bytes,
        sha256: row.sha256_after || row.sha256 || result.sha256_after || result.sha256 || "",
        commit: row.commit || result.commit || "",
        status: "文件",
        source: "observation",
        tool,
        state: "written",
        verificationKind: "none",
        verificationSource: tool,
        ...meta,
      });
    }
  }
  if (tool === "run_command" || tool === "terminal") {
    const hashes = result.new_hashes;
    if (hashes && typeof hashes === "object" && !Array.isArray(hashes)) {
      for (const [key, value] of Object.entries(hashes)) {
        if (value && typeof value === "object") {
          if (value.changed === false || !(value.sha256_after || value.sha256)) continue;
          const path = cleanPath(value.path || key);
          if (!path) continue;
          facts.push({
            path,
            bytes: value.bytes,
            sha256: value.sha256 || value.sha256_after || "",
            commit: value.commit || "",
            status: "命令产物",
            source: "command",
            tool,
            state: "written",
            verificationKind: "none",
            verificationSource: tool,
            ...meta,
          });
        } else if (typeof value === "string" && value) {
          const path = cleanPath(key);
          if (!path) continue;
          facts.push({
            path, bytes: null, sha256: value, commit: "",
            status: "命令产物", source: "command", tool,
            state: "written", verificationKind: "none", verificationSource: tool,
            ...meta,
          });
        }
      }
    }
  }
  return facts;
}

function traceObservationFacts(trace) {
  let facts = [];
  const rounds = Array.isArray(trace?.rounds) ? trace.rounds : [];
  for (const round of rounds) {
    if (!round || typeof round !== "object") continue;
    const batch = Array.isArray(round.observations) && round.observations.length
      ? round.observations
      : (round.observation ? [round.observation] : []);
    for (const observation of batch) {
      facts.push(...observationFacts(observation, { round: round.index ?? null }));
    }
  }
  if (!facts.length && Array.isArray(trace?.events)) {
    for (const event of trace.events) {
      if (!event || event.type !== "tool_succeeded") continue;
      const detail = event.payload && event.payload.detail;
      if (!detail || typeof detail !== "object") continue;
      facts.push(...observationFacts(
        { tool: detail.tool, arguments: detail.arguments, result: detail.result },
        { round: detail.round ?? null, sequence: event.sequence ?? null },
      ));
    }
  }
  return facts;
}

function aggregateFacts(facts, keep = () => true) {
  const map = new Map();
  for (const fact of facts || []) {
    if (!fact || !fact.path) continue;
    const path = cleanPath(fact.path);
    if (!path) continue;
    const view = { ...fact, path };
    if (typeof keep === "function" && !keep(view)) continue;
    const bytes = numeric(fact.bytes);
    const sha256 = String(fact.sha256 || "");
    const commit = String(fact.commit || "");
    let item = map.get(path);
    if (!item) {
      item = {
        path, bytes, sha256, commit,
        state: String(fact.state || "written"),
        verificationKind: String(fact.verificationKind || "none"),
        verificationSource: String(fact.verificationSource || ""),
        status: String(fact.status || ""),
        source: String(fact.source || "trace"),
        evidence: [], history: [], versions: [],
        expected: { sha256: "", bytes: null, commit: "", source: String(fact.source || "") },
        observed: null, fileState: null, preview: {},
        conflict: false, verified: false, openable: true,
      };
      map.set(path, item);
    } else {
      if (item.bytes == null && bytes != null) item.bytes = bytes;
      if (!item.sha256 && sha256) item.sha256 = sha256;
      if (!item.commit && commit) item.commit = commit;
      if (!item.status && fact.status) item.status = String(fact.status);
      const next = String(fact.state || "written");
      if (next === "verified" && item.state !== "verified" && item.state !== "conflict") {
        item.state = "verified";
        item.verificationKind = String(fact.verificationKind || "none");
        item.verificationSource = String(fact.verificationSource || "");
      } else if (item.state === "written" && !["written", "verified"].includes(next)) {
        item.state = next;
        item.verificationKind = String(fact.verificationKind || "none");
        item.verificationSource = String(fact.verificationSource || "");
      }
    }
    const version = {
      sha256, bytes, commit, source: String(fact.source || ""),
      tool: String(fact.tool || ""), round: fact.round ?? null, sequence: fact.sequence ?? null,
    };
    item.versions.push(version);
    item.history.push(version);
    item.evidence.push({ ...version, state: String(fact.state || "written") });
    if (!item.expected.sha256 && sha256) item.expected.sha256 = sha256;
    if (item.expected.bytes == null && bytes != null) item.expected.bytes = bytes;
    if (!item.expected.commit && commit) item.expected.commit = commit;
  }
  const items = [...map.values()];
  for (const item of items) {
    const digests = new Set(item.versions.map(entry => entry.sha256).filter(Boolean));
    if (digests.size > 1) {
      item.conflict = true;
      item.state = "conflict";
      item.verificationKind = "none";
      item.verificationSource = "";
    }
    item.verified = item.state === "verified";
    item.openable = !["missing", "deleted"].includes(item.state);
  }
  return items;
}

function legacyTraceItems(trace, { keep = () => true, status = "" } = {}) {
  const terminal = trace?.terminal && typeof trace.terminal === "object" ? trace.terminal : {};
  const result = terminal.result && typeof terminal.result === "object" ? terminal.result : {};
  const failure = terminal.failure && typeof terminal.failure === "object" ? terminal.failure : {};
  const goal = (result.goal && typeof result.goal === "object" ? result.goal : null)
    || (failure.goal && typeof failure.goal === "object" ? failure.goal : null);
  const resultWithGoal = goal && result.goal !== goal ? { ...result, goal } : result;
  const facts = [...resultFacts(resultWithGoal, { status })];
  const project = trace?.project && typeof trace.project === "object" ? trace.project : {};
  for (const file of Array.isArray(project.filesChanged) ? project.filesChanged : []) {
    if (!file || typeof file !== "object" || !file.path) continue;
    facts.push({
      path: file.path,
      bytes: file.bytes,
      sha256: file.sha256 || file.sha256_after || "",
      commit: file.commit || "",
      status: String(file.status || "文件"),
      source: "project",
      tool: "",
      state: "written",
      verificationKind: "none",
      verificationSource: "project-diff",
    });
  }
  const observedFacts = traceObservationFacts(trace);
  facts.push(...observedFacts);
  return aggregateFacts(facts, keep);
}

/* One shared conservative fallback for traces without a delivery view. It
   merges results, project changes and every recorded write/edit/command hash;
   stdout or a bare filename never becomes a file fact. */
export function deliveryItemsForTrace(trace, { keep = () => true, status } = {}) {
  const terminalStatus = status !== undefined
    ? String(status || "")
    : String(trace?.terminal?.status || "").trim();
  const fromView = deliveryViewItems(trace?.delivery, keep);
  if (fromView !== null) return fromView;
  return legacyTraceItems(trace, { keep, status: terminalStatus });
}

export function artifactCanOpen(item) {
  if (!item) return false;
  if (["missing", "deleted"].includes(String(item.state || ""))) return false;
  if (item.observed && item.observed.exists === false) return false;
  if (item.openable === false) return false;
  return true;
}

export function artifactStateLabel(item, { status = "", previewNote = null } = {}) {
  if (previewNote?.repaired) return "修复预览 · 原片未验收";
  const state = String(item?.state || "written");
  const runtimeStatus = String(status || "").trim();
  if (state === "conflict") return "版本冲突";
  if (state === "deleted") return "已删除";
  if (state === "missing") return "缺少原件";
  if (state === "changed") {
    return item?.verificationSource === "project-diff" ? DELIVERED_WRITE_NOTE : "文件已变更";
  }
  if (state === "delegated") return "专项验收";
  if (state === "unverified") {
    if (item?.verificationKind === "legacy-video-header") return "画面未验证";
    return runtimeStatus && runtimeStatus !== "succeeded" ? "未验收" : "未通过验收";
  }
  if (state === "verified" && runtimeStatus && runtimeStatus !== "succeeded") return "未验收";
  if (state === "verified") {
    const kind = String(item?.verificationKind || "");
    if (kind === "legacy-video-header") return "画面未验证";
    if (kind === "motion-quality") return "质量通过";
    if (kind === "host-probe-video-frames") return "抽帧通过";
    if (kind === "host-header" || kind === "goal" || item?.verificationSource === "goal") return "目标已验证";
    if (kind === "command-result-recomputed") return "功能验证通过";
    if (RECOMPUTED_VERIFICATION_KINDS.has(kind) || item?.verificationSource === "result"
      || item?.verificationSource === "capability") return "文件状态已复核";
    return "已验证";
  }
  if (runtimeStatus && runtimeStatus !== "succeeded") return "未验收";
  if (item?.source === "goal-inventory") return `已有产物 · ${DELIVERED_WRITE_NOTE}`;
  return DELIVERED_WRITE_NOTE;
}

/* General/open runs put their verified outcome in result.goal rather than the
   project or capability `results` list. Fold all result-level shapes into one
   list so Chat, Work and failure cards show the same files. */
export function deliveryArtifacts(result, keep = () => true) {
  const items = aggregateFacts(
    resultFacts(result, { status: "", includeDirectResult: false }),
    keep,
  );
  return items.map(item => ({ path: item.path, bytes: item.bytes ?? null }));
}

const IMAGE_EXTS = new Set(["gif", "png", "jpg", "jpeg", "webp"]);
const VIDEO_EXTS = new Set(["mp4", "webm", "mov", "m4v", "avi", "mkv"]);
const AUDIO_EXTS = new Set(["mp3", "wav", "m4a", "ogg"]);
const OPENABLE_MEDIA_EXTS = new Set(["pdf"]);

function inlineMediaKind(path) {
  const extension = String(path || "").split(".").pop().toLowerCase();
  if (IMAGE_EXTS.has(extension)) return "image";
  if (VIDEO_EXTS.has(extension)) return "video";
  if (AUDIO_EXTS.has(extension)) return "audio";
  return "";
}

function extensionOf(path) {
  return String(path || "").split(".").pop().toLowerCase();
}

function verifiedGoalPaths(goal) {
  const paths = new Set();
  const items = [
    ...(Array.isArray(goal?.verified) ? goal.verified : []),
    ...(Array.isArray(goal?.required) ? goal.required : []),
  ];
  for (const item of items) {
    if (item?.status === "verified" && !legacyVideo(item) && item?.evidence?.path) paths.add(String(item.evidence.path));
  }
  return paths;
}

function approvalLabel(mode) {
  return APPROVAL_LABELS[mode] || APPROVAL_LABELS.consequential;
}

const ACTION_MODES = new Set(RUN_MODES.map(([key]) => key));

/* A message carries a proposal only when the action is a real, non-empty
 * object with the goal the server's parser would have required. An empty `{}`
 * — what the replay used to project onto every assistant message — is not a
 * proposal, and `!action` alone cannot tell the two apart (in JS `{}` is
 * truthy). Being strict here is what keeps blank cards out of the thread. */
export function isExecutionProposal(action) {
  if (!action || typeof action !== "object" || Array.isArray(action)) return false;
  const goal = action.goal;
  if (typeof goal !== "string" || !goal.trim()) return false;
  if (action.mode !== undefined && action.mode !== null && !ACTION_MODES.has(String(action.mode))) return false;
  return true;
}

/* A run-anchored message stays a run mirror even when its proposal is gone
 * from the projection: the anchor, not the action, is what the mirror needs. */
export function messageHasProposal(message) {
  return isExecutionProposal((message || {}).action);
}

function sourcesText(sources) {
  return (sources || []).filter(item => typeof item === "string" && item.trim()).join("\n");
}

/* ------------------------------------------------------------- the proposal */

/** The in-thread proposal: one compact "next step" line, with the editable
 *  goal/mode/sources behind a disclosure. Everything the confirmation
 *  endpoint needs is still a real control in the DOM; the card no longer
 *  interrupts the conversation with a full-width form. */
export function actionCardHtml(message, card = {}) {
  const id = esc(message.id);
  const action = message.action || {};
  const goal = card.draft !== undefined ? card.draft : String(action.goal || "");
  const mode = card.mode || action.mode || "script";
  const sources = card.sources !== undefined ? card.sources : sourcesText(action.sources);
  const busy = !!card.busy;
  const disabled = busy ? " disabled" : "";
  const error = card.error ? `<div class="run-card-error">${esc(card.error)}</div>` : "";
  const reason = action.reason
    ? `<div class="run-card-reason">模型理由：${esc(action.reason)}</div>`
    : "";
  const carried = Number((message.context || {}).messages || 0);
  const modeTitle = (RUN_MODES.find(([key]) => key === mode) || RUN_MODES[0])[1];
  return `<div class="run-card proposal compact" data-card="${id}" data-run-card="${id}">
    <div class="run-card-next">
      <span class="run-card-next-mark">下一步</span>
      <span class="run-card-next-goal">${esc(goal)}</span>
      <span class="run-card-next-mode">${esc(modeTitle)}</span>
      <span class="grow"></span>
      <button type="button" class="a-btn ghost" data-run-cancel="${id}"${disabled}>忽略</button>
      <button type="button" class="a-btn primary" data-run-start="${id}"${disabled}>${busy ? "正在创建运行…" : "开始执行"}</button>
    </div>
    ${error}
    <details class="run-card-more">
      <summary>调整目标与方式 · 确认后才会创建运行 · 不含附件正文</summary>
      <label class="run-card-field">
        <span class="run-card-key">目标</span>
        <textarea class="run-card-input" rows="2" data-run-goal
          placeholder="这次运行要达成什么"${disabled}>${esc(goal)}</textarea>
      </label>
      <div class="run-card-field">
        <span class="run-card-key">方式</span>
        <div class="run-card-modes" role="group" aria-label="执行方式">
          ${RUN_MODES.map(([key, title, desc]) => `<button type="button"
            class="run-card-mode${key === mode ? " active" : ""}" aria-pressed="${key === mode}"
            data-run-mode="${esc(key)}" title="${esc(desc)}"${disabled}>${esc(title)}</button>`).join("")}
        </div>
      </div>
      ${mode === "research" ? `<label class="run-card-field">
        <span class="run-card-key">来源</span>
        <textarea class="run-card-input" rows="3" data-run-sources
          placeholder="每行一个 http(s) URL，最多 5 个"${disabled}>${esc(sources)}</textarea>
      </label>` : ""}
      ${reason}
      <div class="run-card-facts">
        <span class="k">审批</span><span class="v">${esc(approvalLabel(card.approval))}</span>
        <span class="k">工作区</span><span class="v">本次运行独立目录</span>
        ${carried ? `<span class="k">上下文</span><span class="v">携带本对话 ${num(carried)} 条</span>` : ""}
      </div>
    </details>
  </div>`;
}

/* -------------------------------------------------------------- the mirror */

/** One token for what a round ended up doing. Deliberately coarse: the card
 *  mirrors the run, it does not replace the run's own evidence view. */
export function verdictOf(observation) {
  const seen = observation || {};
  const result = seen.result || {};
  if ((seen.decision || {}).allowed === false) return "未获授权";
  const failure = seen.failure || result.failure || seen.error || result.error;
  if (failure) return String(failure.code || failure.message || failure).slice(0, 40);
  if (seen.blocked || result.blocked) return "受阻";
  if (result.exit_code !== undefined) return result.exit_code === 0 ? "退出码 0" : `退出码 ${result.exit_code}`;
  if (result.changed === true) return "已写入";
  if (result.changed === false) return "无变化";
  if (result.reconciled === false || result.computed === false) return "无法完成";
  if (result.fetched === false) return "抓取失败";
  return "完成";
}

/**
 * The card's projection of one run. ``live`` carries what the stream knows but
 * the trace does not (status, pending approval, cost, finish). ``describeRow``
 * is the viewer's own one-line tool description, so the mirror speaks the same
 * language as the run's evidence view.
 */
export function mirrorFrom(snapshot, live = {}, describeRow = null) {
  const trace = snapshot || {};
  const rounds = trace.rounds || [];
  const terminal = trace.terminal || {};
  const terminalResult = terminal.result || {};
  const keep = artifactPathFilter(trace.project);
  const artifact = terminalResult.artifact || {};
  const goal = terminalResult.goal || (terminal.failure || {}).goal || null;
  const status = String(live.status || terminal.status || "").trim();
  const answer = String(
    terminalResult.answer || terminalResult.summary || terminalResult.final_response || "",
  ).trim() || (keep(artifact) ? `已生成 ${artifact.path}（${num(artifact.bytes || 0)} B）。` : "");
  const deliveryItems = deliveryItemsForTrace(trace, {
    keep, status: status || String(terminal.status || "").trim(),
  });
  const artifacts = deliveryItems.map(item => ({ path: item.path, bytes: item.bytes ?? null }));
  const artifactsUnverified = deliveryItems.length > 0
    && deliveryItems.some(item => item.state !== "verified");
  const recent = rounds.slice(-96).map(round => {
      const observation = round.observation;
      const tool = (observation || {}).tool
        || ((round.proposal || {}).steps || []).map(step => step.tool).join("+");
      /* A round with a proposal but no observation has not executed yet — it
         is waiting at the gate or about to run. Saying "完成" there, or asking
         the viewer to describe an empty result, would both be invented. */
      const waiting = !observation;
      return {
        n: round.index || 0,
        tool: tool || "—",
        verdict: waiting
          ? (((round.decision || {}).allowed === false) ? "未获授权" : "等待")
          : verdictOf(observation),
        detail: !waiting && describeRow ? String(describeRow(observation) || "").slice(0, 90) : "",
      };
    });
  return {
    previousRows: recent.slice(0, -3),
    rows: recent.slice(-3),
    rounds: rounds.length,
    artifacts,
    artifactsUnverified,
    deliveryItems,
    answer,
    status,
    verified: (terminal.result || {}).verified === true,
    goal,
    previewNotes: (trace.previewNotes && typeof trace.previewNotes === "object") ? trace.previewNotes : {},
    failure: terminal.failure || null,
    cost: live.cost || null,
    pending: live.pending || null,
    deciding: live.deciding || null,
    error: String(live.error || "").trim(),
    finished: !!live.finished,
  };
}

function pendingHtml(pending, mirror) {
  if (!pending) return "";
  const args = Object.entries(pending.arguments || {})
    .map(([key, value]) => {
      const text = String(value);
      return `${key}=${text.length > 60 ? text.slice(0, 60) + "…" : text}`;
    }).join(", ");
  /* A submitted decision only covers the gate it was submitted for: the
     moment the server hands over a different one, the buttons are live again. */
  const deciding = mirror.deciding && mirror.deciding.pendingId === pending.id
    ? mirror.deciding
    : null;
  const state = deciding
    ? `<span class="run-card-hint">${deciding.allow ? "已允许 · 等待继续…" : "已拒绝 · 运行将终止…"}</span>`
    : (pending.expiresIn ? `<span class="run-card-hint">${num(pending.expiresIn)} 秒后按默认处理</span>` : "");
  return `<div class="run-card-approval">
    <div class="run-card-approval-head">
      <span class="run-card-key">第 ${esc(pending.round)} 轮 · 需要授权</span>
      <span class="grow"></span>${state}
    </div>
    <div class="run-card-approval-body"><code>${esc(pending.tool)}(${esc(args)})</code></div>
    <div class="run-card-actions">
      <button type="button" class="a-btn ghost" data-run-deny="${esc(pending.id)}"${deciding ? " disabled" : ""}>拒绝</button>
      <button type="button" class="a-btn primary" data-run-allow="${esc(pending.id)}"${deciding ? " disabled" : ""}>允许</button>
    </div>
  </div>`;
}

// Classes are the viewer's own badge tones (design.css): run = live accent,
// pass = ok, deny = bad. The mirror must not invent a third vocabulary.
const STATUS_BADGE = {
  planned: ["run", "已计划"],
  running: ["run", "运行中"],
  succeeded: ["pass", "已完成"],
  failed: ["deny", "失败"],
  stopped: ["", "已停止"],
};

export function runMirrorHtml(message, mirror = {}, anchors = {}) {
  const id = esc(message.id);
  const action = message.action || {};
  const run = anchors.run || {};
  const goal = String(run.goal || action.goal || "");
  // run.mode is what the operator approved (the anchor records it); action.mode
  // is only the model's first draft and may have been switched at the card.
  const runMode = run.mode || action.mode || "script";
  const state = mirror.status || (mirror.finished ? "succeeded" : "running");
  const legacy = (mirror.goal?.required || []).filter(legacyVideo);
  const [tone, label] = state === "succeeded" && legacy.length
    ? ["", "历史运行 · 画面未验证"] : STATUS_BADGE[state] || ["run", state];
  const renderRows = list => `<div class="run-card-rows">${list.map(row => `<div class="run-card-row">
        <span class="rno">#${esc(row.n)}</span>
        <span class="tool">${esc(row.tool)}</span>
        ${row.detail ? `<span class="detail">${esc(row.detail)}</span>` : ""}
        <span class="grow"></span>
        <span class="verdict">${esc(row.verdict)}</span>
      </div>`).join("")}</div>`;
  const previous = mirror.previousRows || [];
  const earlier = previous.length ? `<details class="fc-previous" data-previous-rounds data-activity-key="previous:${id}"><summary>之前的 ${previous.length} 轮</summary>
    ${mirror.rounds > 96 ? '<small>这里只显示最近 96 轮，完整记录可在 Work 中查看。</small>' : ""}
    ${renderRows(previous)}</details>` : "";
  const rows = mirror.rows?.length ? earlier + renderRows(mirror.rows)
    : `<div class="run-card-rows waiting"><span class="run-card-hint">${mirror.finished ? "这次运行没有留下可读的轮次" : "等待 Runtime 的第一个轮次…"}</span></div>`;
  const runId = String(run.id || "");
  const verifiedPaths = verifiedGoalPaths(mirror.goal);
  const richByPath = new Map(
    (Array.isArray(mirror.deliveryItems) ? mirror.deliveryItems : [])
      .map(item => [String(item.path || ""), item]),
  );
  const mediaItems = [], otherItems = [];
  for (const item of mirror.artifacts || []) {
    const path = String(item.path || "");
    const kind = inlineMediaKind(path);
    const rich = richByPath.get(path);
    const openable = !rich || artifactCanOpen(rich);
    if (kind && runId && openable) mediaItems.push({ ...item, path, kind });
    else otherItems.push({ ...item, path, openable });
  }
  const mediaUrl = path => `/api/runs/${encodeURIComponent(runId)}/workspace-media?path=${encodeURIComponent(path)}`;
  const previewUrl = path => `/api/runs/${encodeURIComponent(runId)}/workspace-preview?path=${encodeURIComponent(path)}`;
  const artifactState = path => {
    if (mirror.previewNotes?.[path]?.repaired) return "修复预览 · 原片未验收";
    if (legacy.some(item => item.evidence?.path === path)) return "画面未验证";
    const rich = richByPath.get(path);
    if (rich) return artifactStateLabel(rich, { status: state, previewNote: mirror.previewNotes?.[path] });
    if (mirror.artifactsUnverified) return "未验收";
    if (!verifiedPaths.has(path)) return "已有产物";
    return inlineMediaKind(path) === "video" ? "抽帧通过" : "已验证";
  };
  const media = mediaItems.length
    ? `<div class="run-card-media-grid" data-run-media-grid>${mediaItems.map(item => {
        const url = mediaUrl(item.path);
        const note = mirror.previewNotes?.[item.path]?.note || "";
        const caption = `<figcaption><span>${esc(item.path)}</span><span class="run-card-media-meta">${item.kind === "video" ? `<a href="${esc(url)}" target="_blank" rel="noopener">原始文件</a>` : ""}<small>${esc(artifactState(item.path))}</small></span></figcaption>${note ? `<div class="run-card-media-note" data-media-note>${esc(note)}</div>` : ""}`;
        if (item.kind === "video") {
          const preview = previewUrl(item.path);
          return `<figure class="run-card-media" data-run-media="video" data-media-path="${esc(item.path)}"><video class="run-card-media-el" controls preload="metadata" playsinline src="${esc(preview)}"></video><div class="run-card-media-fallback">浏览器无法内联播放此格式 · <a href="${esc(url)}" target="_blank" rel="noopener">打开原始文件</a></div>${caption}</figure>`;
        }
        if (item.kind === "audio") {
          return `<figure class="run-card-media" data-run-media="audio" data-media-path="${esc(item.path)}"><audio class="run-card-media-el run-card-media-audio" controls preload="metadata" src="${esc(url)}"></audio>${caption}</figure>`;
        }
        return `<figure class="run-card-media" data-run-media="image" data-media-path="${esc(item.path)}"><a href="${esc(url)}" target="_blank" rel="noopener"><img class="run-card-media-el" src="${esc(url)}" alt="${esc(item.path)}" loading="lazy"></a>${caption}</figure>`;
      }).join("")}</div>`
    : "";
  const artifacts = otherItems.length
    ? `<div class="run-card-artifacts">${otherItems.map(item => {
        const path = String(item.path || "");
        const ext = extensionOf(path);
        const openable = item.openable !== false;
        const textOpenable = /\.(md|markdown|txt|html|htm|svg|css|js|ts|py|json|csv|yaml|yml|rs|c|cpp|sh|sql|diff|patch)$/i.test(path);
        const open = openable && runId && textOpenable
          ? `<button type="button" class="artifact-open-btn" data-artifact-path="${esc(path)}" data-artifact-run="${esc(runId)}">打开工作区</button>`
          : (openable && runId && OPENABLE_MEDIA_EXTS.has(ext)
            ? `<a class="artifact-open-btn run-card-file-open" href="${esc(mediaUrl(path))}" target="_blank" rel="noopener">打开文件</a>`
            : "");
        const preview = openable && runId ? previewButton(path, runId) : "";
        return `<div class="run-card-artifact">${fileMark(path)}<span class="path">${esc(path)}</span>
          <span class="grow"></span><span class="bytes">${item.bytes == null ? "大小未记录" : `${num(item.bytes || 0)} B`}</span><span class="run-card-hint">${esc(artifactState(path))}</span>${open}${preview}${open || preview ? "" : `<button type="button" class="chat-act" data-path-copy="${esc(path)}">复制路径</button>`}</div>`;
      }).join("")}</div>`
    : "";
  const failure = mirror.failure
    ? `<div class="run-card-error">${esc(mirror.failure.code || "失败")} · ${esc(mirror.failure.message || "")}</div>`
    : (mirror.error ? `<div class="run-card-error">${esc(mirror.error)}</div>` : "");
  const facts = [];
  if (mirror.rounds) facts.push(`第 ${num(mirror.rounds)} 轮`);
  if (mirror.cost && mirror.cost.microusd !== undefined) facts.push(`${num(mirror.cost.microusd)} µUSD`);
  if (mirror.verified) facts.push("链已校验");
  const actions = [];
  if (mirror.finished && run.id) {
    actions.push(`<button type="button" class="a-btn" data-case-open="${esc(run.id)}">交给治理复核</button>`);
  }
  if (!mirror.finished && run.id) {
    actions.push(`<button type="button" class="a-btn ghost" data-run-stop="${esc(run.id)}">停止</button>`);
  }
  if (run.id) {
    actions.push(`<button type="button" class="a-btn" data-run-open="${esc(run.id)}">在 Work 中打开</button>`);
  }
  const answerText = chatVisibleText(mirror.answer || "");
  const answer = messageDisplayLimit({ text: answerText })
    ? `<pre>${esc(displayText(answerText, 2400))}</pre>` : renderMarkdown(answerText);
  const process = `<details class="run-card-process" data-run-process${mirror.finished ? "" : " open"}>
    <summary><span>执行过程</span><span class="run-card-hint">${mirror.rounds ? `${num(mirror.rounds)} 轮` : "等待运行"}</span></summary>
    ${goal ? `<div class="run-card-goal">${esc(goal)}</div>` : ""}
    ${rows}
  </details>`;
  return `<div class="run-card mirror" data-card="${id}" data-run-card="${id}" data-run="${esc(run.id || "")}">
    <div class="run-card-head">
      <span class="run-card-title">${esc(modeLabel(runMode))}运行</span>
      <span class="grow"></span>
      <span class="badge ${tone}"><span class="dot"></span>${esc(label)}</span>
    </div>
    ${process}
    ${answerText ? `<div class="run-card-answer chat-md">${answer}</div>` : ""}
    ${goalStatusHtml(mirror.goal, { compact: true })}
    ${pendingHtml(mirror.pending, mirror)}
    ${media || artifacts ? `<div class="fc-files-head">${mirror.finished ? "产物" : "运行中生成的文件"} · ${mediaItems.length + otherItems.length} 个</div>` : ""}
    ${media}
    ${artifacts}
    ${failure}
    ${facts.length ? `<div class="run-card-meta">${facts.map(fact => `<span>${esc(fact)}</span>`).join("")}</div>` : ""}
    <div class="run-card-actions">${actions.join("")}</div>
  </div>`;
}