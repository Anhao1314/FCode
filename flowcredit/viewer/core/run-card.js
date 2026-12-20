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

/* General/open runs put their verified outcome in result.goal rather than the
   project or capability `results` list. Fold all three shapes into one list so
   Chat, Work and failure cards show the same files. */
export function deliveryArtifacts(result, keep = () => true) {
  const resultList = Array.isArray(result?.results) ? result.results.filter(entry => entry && entry.path && keep(entry)) : [];
  if (resultList.length) {
    return resultList.map(entry => ({ path: entry.path, bytes: entry.bytes ?? null }));
  }
  const artifact = result?.artifact;
  if (artifact && artifact.path && keep(artifact)) {
    return [{ path: artifact.path, bytes: artifact.bytes ?? null }];
  }
  const goal = result?.goal || {};
  const byPath = new Map();
  const verifiedItems = [
    ...(Array.isArray(goal.verified) ? goal.verified : []),
    ...(Array.isArray(goal.required) ? goal.required : []),
  ];
  for (const item of verifiedItems) {
    const evidence = item?.evidence;
    if (item?.status === "verified" && evidence?.path && keep({ path: evidence.path })) {
      byPath.set(evidence.path, { path: evidence.path, bytes: evidence.bytes ?? null });
    }
  }
  for (const item of Array.isArray(goal.artifacts) ? goal.artifacts : []) {
    if (item?.path && keep(item) && !byPath.has(item.path)) {
      byPath.set(item.path, { path: item.path, bytes: item.bytes ?? null });
    }
  }
  return [...byPath.values()];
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
  const answer = String(
    terminalResult.answer || terminalResult.summary || terminalResult.final_response || "",
  ).trim() || (keep(artifact) ? `已生成 ${artifact.path}（${num(artifact.bytes || 0)} B）。` : "");
  let artifacts = deliveryArtifacts({ ...terminalResult, goal }, keep);
  if (!artifacts.length) {
    // A failed/stopped run often has no terminal.result. Preserve the
    // artifacts that the trace itself recorded (project files or write/edit
    // observations) and keep them explicitly unverified.
    const paths = new Map();
    for (const file of trace.project?.filesChanged || []) {
      if (keep(file)) paths.set(String(file.path), null);
    }
    if (!paths.size) {
      for (const round of rounds) {
        const observation = round?.observation || {};
        if (!["write_file", "edit_file"].includes(String(observation.tool || ""))) continue;
        const observed = observation.result || {};
        if (keep(observed) && observed.changed !== false) {
          paths.set(String(observed.path), observed.bytes ?? null);
        }
      }
    }
    artifacts = [...paths.entries()].map(([path, bytes]) => ({ path, bytes }));
  }
  const artifactsUnverified = artifacts.length > 0
    && String(live.status || terminal.status || "").trim() !== "succeeded";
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
    answer,
    status: String(live.status || terminal.status || "").trim(),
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
  const mediaItems = [], otherItems = [];
  for (const item of mirror.artifacts || []) {
    const path = String(item.path || "");
    const kind = inlineMediaKind(path);
    if (kind && runId) mediaItems.push({ ...item, path, kind });
    else otherItems.push(item);
  }
  const mediaUrl = path => `/api/runs/${encodeURIComponent(runId)}/workspace-media?path=${encodeURIComponent(path)}`;
  const previewUrl = path => `/api/runs/${encodeURIComponent(runId)}/workspace-preview?path=${encodeURIComponent(path)}`;
  const artifactState = path => {
    if (mirror.previewNotes?.[path]?.repaired) return "修复预览 · 原片未验收";
    if (legacy.some(item => item.evidence?.path === path)) return "画面未验证";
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
        const textOpenable = /\.(md|markdown|txt|html|htm|svg|css|js|ts|py|json|csv|yaml|yml|rs|c|cpp|sh|sql|diff|patch)$/i.test(path);
        const open = runId && textOpenable
          ? `<button type="button" class="artifact-open-btn" data-artifact-path="${esc(path)}" data-artifact-run="${esc(runId)}">打开工作区</button>`
          : (runId && OPENABLE_MEDIA_EXTS.has(ext)
            ? `<a class="artifact-open-btn run-card-file-open" href="${esc(mediaUrl(path))}" target="_blank" rel="noopener">打开文件</a>`
            : "");
        const preview = runId ? previewButton(path, runId) : "";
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