import { artifactPathFilter } from "../core/artifact-paths.js";
import { artifactButton } from "./artifact-workspace.js";
import { previewButton } from "../core/preview-target.js";
import { goalStatusHtml } from "../core/goal-status.js";
import { deliveryArtifacts } from "../core/run-card.js";
"use strict";

import { esc } from "../core/format.js";

/* Real-project Work: command parsing and project-only presentation. */
export function parseVerificationCommand(text) {
  const input = String(text || "").trim();
  if (!input) return null;
  const parts = [];
  const pattern = /"((?:\\.|[^"\\])*)"|'((?:\\.|[^'\\])*)'|(\S+)/g;
  let cursor = 0;
  let match;
  while ((match = pattern.exec(input))) {
    if (match.index !== cursor) return null;
    const value = match[3] !== undefined ? match[3] : (match[1] ?? match[2] ?? "");
    parts.push(match[3] !== undefined ? value : value.replace(/\\([\\"'])/g, "$1"));
    cursor = pattern.lastIndex;
    if (input[cursor] && !/\s/.test(input[cursor])) return null;
    while (/\s/.test(input[cursor] || "")) cursor += 1;
    pattern.lastIndex = cursor;
  }
  if (!parts.length || !parts[0]) return null;
  return { name: `项目测试：${parts.join(" ")}`.slice(0, 200), command: parts[0], args: parts.slice(1), expectExitCode: 0, timeoutSeconds: 120 };
}

export function isProjectTrace(trace) {
  return !!trace?.task?.binding?.spec?.project?.path;
}

export function projectRunSpec(project) {
  const path = String(project?.path || "").trim();
  const verification = parseVerificationCommand(project?.verification);
  if (!path) throw new Error("请先选择本地项目");
  if (!verification) throw new Error("请填写项目独立验证命令，例如 npm test、pytest -q、cargo test");
  return {
    mode: "open",
    project: { path },
    verification,
    reportPath: "FCODE_RESULT.md",
  };
}

export function directWorkRunSpec(project) {
  return String(project?.path || "").trim()
    ? projectRunSpec(project)
    : { mode: "open", reportPath: "FCODE_RESULT.md" };
}

export function createProjectWork({ esc }) {
  const folderIcon = '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M3 7a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z"/></svg>';

  function projectAttachBody(project) {
    return `<div class="project-attach-form">
      <label>本地项目绝对路径<input type="text" data-project-path value="${esc(project.path)}" placeholder="/Users/you/code/my-project" spellcheck="false"></label>
      <label>独立验证命令<input type="text" data-project-verification value="${esc(project.verification)}" placeholder="npm test / pytest -q / cargo test" spellcheck="false"></label>
      <div class="attach-rule">复制到本次运行的隔离副本后修改；不会写回原目录。排除 .git、依赖、缓存、.env 与私钥；上限 2,000 文件 / 32 MiB。</div>
      <div class="attach-rule">支持白名单内的 Python / Node / Rust / Go / JVM / .NET / Ruby 等测试命令，无 shell。完整默认集见 commands.json 或 docs/general-capabilities.md。最终由 Runtime 在冻结副本上独立复跑，模型自己跑过不算验证。</div>
    </div>`;
  }

  function projectComposerHtml(project, editing = false) {
    const p = project || {};
    const path = String(p.path || "").trim();
    const label = String(p.name || "").trim() || path.split("/").filter(Boolean).pop() || "选择项目";
    const chev = '<svg viewBox="0 0 16 16" width="12" height="12" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="m4 6 4 4 4-4"/></svg>';
    if (!editing) {
      return `<div class="project-context-bar">
        <div class="project-chip${path ? " has-project" : " is-empty"}">
          ${path ? `<button type="button" class="project-chip-detach" data-project-context-clear title="取消选择当前项目" aria-label="取消选择当前项目"><svg viewBox="0 0 16 16" width="11" height="11" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" aria-hidden="true"><path d="M4.5 4.5l7 7M11.5 4.5l-7 7"/></svg></button>` : ""}
          <button class="project-context-button" type="button" data-zk-project-toggle aria-expanded="false" aria-haspopup="menu" aria-controls="zk-project-menu" title="选择项目">
            <span class="project-context-icon">${folderIcon}</span><span class="project-context-name">${esc(label)}</span><span class="project-context-mode">${path ? "隔离副本" : "添加项目（可选）"}</span><span class="project-context-chevron">${chev}</span>
          </button>
        </div>
        <button type="button" class="project-chip-settings" data-project-context-edit aria-expanded="false" title="设置路径与验证命令" aria-label="设置路径与验证命令"><svg viewBox="0 0 20 20" width="14" height="14" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" aria-hidden="true"><path d="M3.5 6h13M3.5 14h13"/><circle cx="7.5" cy="6" r="1.8"/><circle cx="12.5" cy="14" r="1.8"/></svg></button>
      </div>`;
    }
    return `<div class="project-quick-edit" role="dialog" aria-label="工作项目设置">
      <div class="project-quick-head"><b>工作项目</b><span>只修改隔离副本，不写回原目录</span></div>
      <label>项目绝对路径<input type="text" data-project-path value="${esc(path)}" placeholder="/Users/you/code/my-project" spellcheck="false" autocomplete="off"></label>
      <label>验证命令<input type="text" data-project-verification value="${esc(p.verification || "")}" placeholder="npm test / pytest -q / cargo test" spellcheck="false" autocomplete="off"></label>
      <div class="project-quick-foot"><span>完成后由 Runtime 独立复跑</span><button type="button" class="a-btn" data-project-context-done>完成</button></div>
    </div>`;
  }

  function projectContextHtml(trace) {
    const spec = trace?.task?.binding?.spec || {};
    if (!spec.project?.path) return "";
    const verification = spec.verification || {};
    const command = [verification.command, ...(verification.args || [])].filter(Boolean).join(" ");
    return `<div class="project-context"><span class="project-context-mark">${folderIcon}</span><b title="${esc(spec.project.path)}">${esc(spec.project.path.split("/").pop() || "项目")}</b><span class="project-context-path" title="${esc(spec.project.path)}">${esc(spec.project.path)}</span><code>${esc(command)}</code><span class="project-isolated">隔离副本</span></div>`;
  }

  function projectTabsHtml(trace, active = "activity") {
    const count = trace.project?.filesChanged?.length || 0;
    return [["activity", "执行"], ["changes", `变更${count ? ` ${count}` : ""}`], ["files", "文件"]].map(([key, label]) =>
      `<button type="button" role="tab" data-work-tab="${key}" aria-selected="${active === key}" class="work-view-tab${active === key ? " active" : ""}">${label}</button>`
    ).join("");
  }

  function projectOutcomeHtml(trace) {
    const terminal = trace?.terminal || {};
    if (!terminal.status) return "";
    const succeeded = terminal.status === "succeeded";
    const count = trace.project?.filesChanged?.length || 0;
    const failure = terminal.failure || {};
    const message = failure.message || failure.code || "任务未能完成，请查看执行过程。";
    const goal = terminal.result?.goal || failure.goal || null;
    return `<section class="project-outcome ${succeeded ? "succeeded" : "failed"}" aria-label="任务结果">
      <div class="project-outcome-icon">${succeeded ? "✓" : "!"}</div>
      <div class="project-outcome-copy"><h2>${succeeded ? "任务已完成" : "任务未完成"}</h2><p>${succeeded ? `已在隔离副本中完成修改，并通过独立验证。${count ? `共变更 ${count} 个文件。` : "没有文件变更。"}` : esc(message)}</p>${goalStatusHtml(goal, { compact: true })}</div>
      <div class="project-outcome-actions">${succeeded
        ? '<button type="button" data-work-tab="changes">查看变更</button><button type="button" data-work-tab="files">浏览文件</button>'
        : '<button type="button" class="a-btn" data-act="retry">重试任务</button>'}</div>
    </section>`;
  }

  function diffHtml(patch) {
    return String(patch || "").split("\n").slice(0, 4000).map(line => {
      const kind = line.startsWith("+") && !line.startsWith("+++") ? "add"
        : line.startsWith("-") && !line.startsWith("---") ? "del"
        : line.startsWith("@@") ? "hunk" : "ctx";
      return `<div class="project-diff-line ${kind}">${esc(line) || " "}</div>`;
    }).join("");
  }

  /* 交付状态条：状态全部来自服务端回执（apply/revert/publish.json），
     刷新或重启后一致。每个状态只给当下合法的下一步，没有一个"什么都能点"
     的按钮。第二步（推送 / 开 PR）是对外动作，沿用两击确认。 */
  const DELIVERY_ACTIONS = {
    "not-applied": [
      { act: "apply", label: "应用到原项目", confirm: "再点一次确认应用" },
      { act: "apply-branch", label: "应用到新分支", confirm: "再点一次确认建分支并提交" },
    ],
    applied: [
      { act: "revert", label: "撤销应用", confirm: "再点一次确认撤销" },
      { act: "apply-branch", label: "改到新分支", confirm: "再点一次确认建分支并提交" },
    ],
    branch: [
      { act: "revert", label: "撤销这次提交", confirm: "再点一次确认撤销（追加反向提交）" },
      { act: "push", label: "推送分支", confirm: "再点一次确认推送" },
    ],
    pushed: [
      { act: "revert", label: "撤销这次提交", confirm: "再点一次确认撤销（追加反向提交）" },
      { act: "pr", label: "开 Pull Request", confirm: "再点一次确认创建 PR" },
    ],
    reverted: [
      { act: "apply", label: "重新应用", confirm: "再点一次确认应用" },
    ],
    "pull-request": [],
  };

  const DELIVERY_LABEL = {
    "not-applied": "未应用 · 原目录未修改",
    applied: "已应用到原目录",
    branch: "已提交到分支",
    pushed: "已推送到远端",
    reverted: "已撤销",
    "pull-request": "已开 Pull Request",
  };

  function deliveryBarHtml(project) {
    const delivery = project && project.delivery;
    const stage = (delivery && delivery.stage) || "not-applied";
    const ready = Boolean(project && project.patchAvailable && project.patch);
    // 没有补丁就没有可应用的东西：除「撤销/重新应用」外，写动作都禁用。
    // （旧条件把撤销态一并滤空，导致撤销后没有「重新应用」按钮。）
    const actions = DELIVERY_ACTIONS[stage] || [];
    const detail = [];
    if (delivery && delivery.branch) detail.push(`分支 <code>${esc(delivery.branch)}</code>`);
    if (delivery && delivery.commit) detail.push(`提交 <code>${esc(String(delivery.commit).slice(0, 8))}</code>`);
    const link = delivery && delivery.pullRequest
      ? `<a class="project-delivery-link" href="${esc(delivery.pullRequest)}" target="_blank" rel="noopener">打开 PR</a>`
      : (delivery && delivery.compareUrl
        ? `<a class="project-delivery-link" href="${esc(delivery.compareUrl)}" target="_blank" rel="noopener">compare 链接</a>`
        : "");
    const buttons = actions.length
      ? actions.map(a => `<button class="a-btn${a.act === "apply" || a.act === "apply-branch" ? " primary" : ""}" data-project-deliver="${a.act}" data-confirm="${esc(a.confirm)}"${ready ? "" : " disabled"}>${esc(a.label)}</button>`).join("")
      : '<span class="project-delivery-done">交付完成</span>';
    return `<div class="project-delivery" data-delivery-stage="${esc(stage)}">
        <span class="project-delivery-stage">${esc(DELIVERY_LABEL[stage] || stage)}</span>
        ${detail.length ? `<span class="project-delivery-detail">${detail.join(" · ")}</span>` : ""}
        <span class="grow"></span>${link}${buttons}
      </div>`;
  }

  function projectResultHtml(trace) {
    const project = trace.project;
    if (!project) return `<div class="work-pane-empty"><b>代码变更会出现在这里</b><span>任务完成后，可逐行检查 Patch，再下载应用。</span></div>`;
    const changes = project.filesChanged || [];
    const patch = project.patch || "";
    const terminalStatus = String(trace?.terminal?.status || "");
    const verified = !terminalStatus || terminalStatus === "succeeded";
    const delivery = verified
      ? deliveryBarHtml(project)
      : `<div class="project-delivery" data-delivery-stage="unverified"><span class="project-delivery-stage">未验收 · 不提供应用或发布</span><span class="project-delivery-detail">任务终态为 ${esc(terminalStatus)}；请先修复并重新验证。</span></div>`;
    return `<section class="card project-result" data-project-result="${esc(trace.task?.id || "")}">
      <div class="project-result-head"><div><span class="eyebrow">CODE REVIEW</span><h3>${changes.length} 个文件变更</h3></div><span class="project-isolated">原目录未修改</span></div>
      <div class="project-result-layout">
        <div class="project-file-list" aria-label="变更文件">${changes.length ? changes.map(file => `<button data-project-file="${esc(file.path)}"><span class="project-file-status">${esc(file.status)}</span><span>${esc(file.path)}</span></button>`).join("") : '<div class="attach-empty">没有代码变更</div>'}</div>
        <div class="project-diff">${patch ? diffHtml(patch) : '<div class="attach-empty">运行结束后可查看 Patch</div>'}</div>
      </div>
      <pre class="project-file-content" data-project-file-content hidden></pre>
      ${delivery}
      <div class="project-result-foot"><span>${esc(project.stat || "无统计变更")}</span><span class="grow"></span><button class="a-btn" data-project-patch${project.patchAvailable && patch ? "" : " disabled"}>下载 changes.patch</button></div>
    </section>`;
  }

  function projectFilesHtml(trace) {
    const workspace = trace.projectWorkspace;
    if (!workspace) return `<div class="work-pane-empty"><b>正在读取工作区…</b><span>文件来自本次任务的隔离副本。</span></div>`;
    const entries = workspace.entries || [];
    if (workspace.error) return `<div class="work-pane-empty"><b>无法读取工作区</b><span>${esc(workspace.error)}</span></div>`;
    const changed = new Map((trace.project?.filesChanged || []).map(file => [file.path, file.status]));
    return `<section class="card project-files" data-project-files="${esc(trace.task?.id || "")}">
      <div class="project-files-head"><div><b>任务工作区</b><span>${entries.length} 个文件 · 只读预览</span></div><span class="project-isolated">隔离副本</span></div>
      <div class="project-browser">
        <div class="project-file-list" aria-label="工作区文件">${entries.length ? entries.map(file => `<button data-project-file="${esc(file.path)}"><span class="project-file-status">${esc(changed.get(file.path) || "·")}</span><span>${esc(file.path)}</span><small>${esc(file.bytes)} B</small></button>`).join("") : '<div class="attach-empty">工作区还没有文件</div>'}</div>
        <pre class="project-file-content project-browser-content" data-project-file-content>选择左侧文件查看内容</pre>
      </div>
    </section>`;
  }

  const MEDIA_TYPES = {
    gif: "image", png: "image", jpg: "image", jpeg: "image", webp: "image",
    mp4: "video", webm: "video", mov: "video", m4v: "video", avi: "video", mkv: "video",
    mp3: "audio", wav: "audio", m4a: "audio", ogg: "audio",
  };
  const BROWSER_VIDEO_TYPES = new Set(["mp4", "webm"]);
  const HTML_TYPES = new Set(["html", "htm"]);
  const mediaUrl = (runId, file) => {
    const extension = String(file.path || "").split(".").pop().toLowerCase();
    const route = file.kind === "video" && !BROWSER_VIDEO_TYPES.has(extension)
      ? "workspace-preview" : "workspace-media";
    return `/api/runs/${encodeURIComponent(runId)}/${route}?path=${encodeURIComponent(file.path)}`;
  };

  /* One quality block for both delivered and failed artifacts: the probe is
     the same deterministic evidence, only the surrounding verdict differs. */
  function qualityBlockHtml(quality, runId, { headless = false } = {}) {
    if (!quality) return "";
    const qualityIssues = Array.isArray(quality.issues) ? quality.issues.slice(0, 5) : [];
    const contact = quality.contact && runId
      ? `/api/runs/${encodeURIComponent(runId)}/quality-frame?name=${encodeURIComponent(quality.contact)}`
      : "";
    const coverage = quality.coverage;
    const covered = Array.isArray(coverage?.covered) ? coverage.covered.length : 0;
    const required = Array.isArray(coverage?.required) ? coverage.required.length : 0;
    const coverageHtml = coverage
      ? `<span>覆盖 ${esc(covered)}/${esc(required)}</span>`
      : "";
    const rigHtml = quality.hip_count !== undefined
      ? `<span>髋 ${esc(Number(quality.hip_count || 0))}</span>
         <span>腿长 ${esc(Number(quality.min_leg_length_px || 0))}px</span>
         <span>髋距 ${esc(Number(quality.max_leg_start_to_hip_px || 0))}px</span>`
      : "";
    const metrics = quality.frame_count || coverage
      ? `<div class="th-delivery-quality-metrics">
          ${coverageHtml}
          ${rigHtml}
          <span>脚-支撑 ${esc(Number(quality.max_foot_pedal_px || 0))}px</span>
          <span>腿/轮 ${esc(Number(quality.leg_wheel_overlap_px2 || 0))}px²</span>
          ${quality.frame_count ? `<span>${esc(Number(quality.frame_count || 0))} 帧</span>` : ""}
        </div>`
      : "";
    const qualityLabel = quality.status === "pass" ? "质量通过"
      : quality.status === "warn" ? "质量警告"
        : quality.status === "fail" ? "质量未通过"
          : quality.status === "unverified" ? "质量未验证" : "质量未知";
    const qualityScore = quality.status === "unverified"
      ? `未验证 · ${esc(covered)}/${esc(required)}`
      : `${esc(Number(quality.score || 0))}/100`;
    return `<div class="th-delivery-quality ${esc(quality.status || "")}" data-project-quality>
      ${headless ? "" : `<div class="th-delivery-quality-head">
        <b>${qualityLabel}</b>
        <span>${qualityScore}</span>
      </div>`}
      ${contact ? `<figure class="th-delivery-quality-frame"><a href="${esc(contact)}" target="_blank" rel="noopener"><img src="${esc(contact)}" alt="确定性帧采样：${esc(Number(quality.frame_count || 0))} 帧" loading="lazy"></a></figure>` : ""}
      ${metrics}
      ${qualityIssues.length ? `<ul>${qualityIssues.map(issue => `<li>${esc(issue)}</li>`).join("")}</ul>` : ""}
    </div>`;
  }

  /* Work capability runs are not project traces: there is no patch or
     filesChanged list. Their terminal payload already carries the artifact
     and delivery report, so the answer can still show what Codex/ZCode show:
     the produced file, a sandboxed preview, and the host quality verdict. */
  function capabilityDeliveryHtml(trace) {
    const result = trace?.terminal?.result || {};
    const keep = artifactPathFilter(trace?.project);
    const artifacts = Array.isArray(result.results) && result.results.length
      ? result.results.filter(entry => entry && entry.path && keep(entry))
      : deliveryArtifacts(result, keep);
    if (!artifacts.length) return "";
    const runId = String(trace?.task?.id || "").replace(/^task-/, "");
    const media = artifacts
      .map(file => {
        const extension = String(file.path || "").split(".").pop().toLowerCase();
        const kind = MEDIA_TYPES[extension];
        return kind && runId ? { ...file, kind, extension } : null;
      })
      .filter(Boolean);
    const mediaHtml = media.map(file => {
      const url = mediaUrl(runId, file);
      const label = `<span>${esc(file.path)}</span><small>${esc(file.status || "")}</small>`;
      if (file.kind === "video") {
        return `<figure class="th-delivery-item"><video class="th-delivery-media" controls preload="metadata" playsinline src="${esc(url)}"></video><figcaption>${label}</figcaption></figure>`;
      }
      if (file.kind === "audio") {
        return `<figure class="th-delivery-item"><audio class="th-delivery-media" controls preload="metadata" src="${esc(url)}"></audio><figcaption>${label}</figcaption></figure>`;
      }
      return `<figure class="th-delivery-item"><a href="${esc(url)}" target="_blank" rel="noopener"><img class="th-delivery-media" src="${esc(url)}" alt="${esc(file.path)}" loading="lazy"></a><figcaption>${label}</figcaption></figure>`;
    }).join("");
    const htmlFiles = runId
      ? artifacts.filter(file => HTML_TYPES.has(String(file.path || "").split(".").pop().toLowerCase()))
      : [];
    const htmlHtml = htmlFiles.map(file =>
      `<button type="button" class="th-delivery-open" data-project-html="${esc(file.path)}" data-run-id="${esc(runId)}"><span>${esc(file.path)}</span><small>预览产物</small></button>`
    ).join("");
    const mediaExtras = new Set(["avi", "mov", "m4v", "mkv"]);
    const filesHtml = artifacts
      .filter(file => !media.some(item => item.path === file.path)
        && !htmlFiles.some(item => item.path === file.path))
      .slice(0, 12)
      .map(file => {
        const extension = String(file.path || "").split(".").pop().toLowerCase();
        const open = artifactButton(file.path, runId) || (runId && mediaExtras.has(extension)
          ? `<a class="artifact-open-btn run-card-file-open" href="${esc(`/api/runs/${encodeURIComponent(runId)}/workspace-media?path=${encodeURIComponent(file.path)}`)}" target="_blank" rel="noopener">打开文件</a>`
          : "");
        return `<span class="th-delivery-file"><b>${esc(file.status || "文件")}</b>${esc(file.path)}${open}${previewButton(file.path, runId)}</span>`;
      })
      .join("");
    return `<section class="th-delivery" data-capability-delivery aria-label="交付物">
      <div class="th-delivery-head"><span>交付物</span><span>${artifacts.length} 个文件</span><span class="grow"></span><span class="th-delivery-isolated">本次运行</span></div>
      ${goalStatusHtml(result.goal)}
      ${media.filter(file => file.kind === "video" && trace?.previewNotes?.[file.path]?.note)
        .map(file => `<p class="run-card-media-note" data-media-note>${esc(file.path)} · ${esc(trace.previewNotes[file.path].note)}</p>`).join("")}
      ${mediaHtml ? `<div class="th-delivery-media-grid">${mediaHtml}</div>` : ""}
      ${htmlHtml ? `<div class="th-delivery-html">${htmlHtml}</div>` : ""}
      ${filesHtml ? `<div class="th-delivery-files">${filesHtml}</div>` : ""}
      ${qualityBlockHtml(result.quality, runId)}
    </section>`;
  }

  /* 交付物必须出现在对话里，而不是只藏在右侧 rail。代码任务通常只有
     文件列表；生图/生视频/截图任务还要能在最终回复中直接看到媒体。 */
  function projectDeliveryHtml(trace) {
    const changes = trace?.project?.filesChanged || [];
    if (!changes.length) return "";
    const runId = String(trace?.task?.id || "").replace(/^task-/, "");
    const media = changes
      .map(file => {
        const extension = String(file.path || "").split(".").pop().toLowerCase();
        const kind = MEDIA_TYPES[extension];
        return kind && runId ? { ...file, kind, extension } : null;
      })
      .filter(Boolean);
    const mediaHtml = media.map(file => {
      const url = mediaUrl(runId, file);
      const label = `<span>${esc(file.path)}</span><small>${esc(file.status)}</small>`;
      if (file.kind === "video") {
        return `<figure class="th-delivery-item"><video class="th-delivery-media" controls preload="metadata" playsinline src="${esc(url)}"></video><figcaption>${label}</figcaption></figure>`;
      }
      if (file.kind === "audio") {
        return `<figure class="th-delivery-item"><audio class="th-delivery-media" controls preload="metadata" src="${esc(url)}"></audio><figcaption>${label}</figcaption></figure>`;
      }
      return `<figure class="th-delivery-item"><a href="${esc(url)}" target="_blank" rel="noopener"><img class="th-delivery-media" src="${esc(url)}" alt="${esc(file.path)}" loading="lazy"></a><figcaption>${label}</figcaption></figure>`;
    }).join("");
    const htmlFiles = runId
      ? changes.filter(file => HTML_TYPES.has(String(file.path || "").split(".").pop().toLowerCase()))
      : [];
    const htmlHtml = htmlFiles.map(file =>
      `<button type="button" class="th-delivery-open" data-project-html="${esc(file.path)}" data-run-id="${esc(runId)}"><span>${esc(file.path)}</span><small>预览动画</small></button>`
    ).join("");
    const filesHtml = changes
      .filter(file => !media.some(item => item.path === file.path)
        && !htmlFiles.some(item => item.path === file.path))
      .slice(0, 12)
      .map(file => `<span class="th-delivery-file"><b>${esc(file.status)}</b>${esc(file.path)}${artifactButton(file.path, runId)}${previewButton(file.path, runId)}</span>`)
      .join("");
    const qualityHtml = qualityBlockHtml(trace?.project?.quality, runId);
    return `<section class="th-delivery" data-project-delivery aria-label="交付物">
      <div class="th-delivery-head"><span>交付物</span><span>${changes.length} 个文件</span><span class="grow"></span><span class="th-delivery-isolated">隔离副本</span></div>
      ${mediaHtml ? `<div class="th-delivery-media-grid">${mediaHtml}</div>` : ""}
      ${htmlHtml ? `<div class="th-delivery-html">${htmlHtml}</div>` : ""}
      ${filesHtml ? `<div class="th-delivery-files">${filesHtml}</div>` : ""}
      ${qualityHtml}
    </section>`;
  }

  /* Failed/stopped/denied runs still leave real artifacts on disk. Show what
     exists and what the last deterministic probe said, without pretending it
     is a delivered result. Applies to project, capability and plain general
     runs alike: candidates come from delivery metadata when present, otherwise
     from the trace's own write/edit observations. */
  function incompleteArtifactEntries(trace) {
    const project = trace?.project || {};
    const terminal = trace?.terminal || {};
    const result = terminal.result || {};
    const entries = [];
    const byPath = new Map();
    const keep = artifactPathFilter(project);
    const add = (raw, defaults = {}) => {
      if (!keep(raw)) return;
      const path = String(raw.path);
      if (!path || path.startsWith(".git/")) return;
      const previous = byPath.get(path);
      if (previous) {
        if (!previous.status && defaults.status) previous.status = defaults.status;
        for (const key of ["bytes", "sha256", "status"]) {
          if (raw[key] !== undefined && raw[key] !== null && raw[key] !== "") previous[key] = raw[key];
        }
        return;
      }
      const entry = {
        path,
        status: String(raw.status || defaults.status || "文件"),
        bytes: raw.bytes ?? defaults.bytes ?? 0,
        sha256: raw.sha256 || raw.sha256_after || defaults.sha256 || "",
      };
      byPath.set(path, entry);
      entries.push(entry);
    };
    const changed = Array.isArray(project.filesChanged) ? project.filesChanged : [];
    for (const file of changed) add(file);
    const resultArtifacts = Array.isArray(result.results)
      ? result.results
      : (result.artifact && result.artifact.path ? [result.artifact] : []);
    for (const file of resultArtifacts) add(file);
    if (result.path) add(result);
    if (!entries.length) {
      for (const round of Array.isArray(trace?.rounds) ? trace.rounds : []) {
        const observation = round?.observation || {};
        if (!["write_file", "edit_file"].includes(String(observation.tool || ""))) continue;
        const observed = observation.result || {};
        if (observed.path && observed.changed !== false) {
          add({
            path: observed.path,
            bytes: observed.bytes,
            sha256: observed.sha256_after || observed.sha256,
            status: "文件",
          });
        }
      }
    }
    const primary = entries.find(file => /(?:^|\/)index\.html$/.test(file.path));
    return primary ? [primary, ...entries.filter(file => file !== primary)] : entries;
  }

  function projectArtifactStateHtml(trace) {
    const project = trace?.project || {};
    const quality = project.quality || trace?.terminal?.result?.quality;
    const goal = trace?.terminal?.failure?.goal || trace?.terminal?.result?.goal || null;
    const changes = incompleteArtifactEntries(trace);
    if (!quality && !changes.length) return "";
    const runId = String(trace?.task?.id || "").replace(/^task-/, "");
    const primary = changes.find(file => /(?:^|\/)index\.html$/.test(String(file.path || "")));
    const files = changes.slice(0, 8).map(file => {
      const role = primary ? (file === primary ? "主产物" : "辅助文件") : (file.status || "文件");
      return `<span class="th-artifact-file"><b>${esc(role)}</b>${esc(file.path || "")}${primary ? `<small>${esc(file.status || "")}</small>` : ""}${artifactButton(file.path, runId)}${previewButton(file.path, runId)}</span>`;
    }).join("");
    const more = changes.length > 8 ? `<span class="th-artifact-more">+${changes.length - 8}</span>` : "";
    const covered = Array.isArray(quality?.coverage?.covered) ? quality.coverage.covered.length : 0;
    const required = Array.isArray(quality?.coverage?.required) ? quality.coverage.required.length : 0;
    const qualityFacts = quality ? [
      quality.status === "unverified" ? "质量未检验" : `质量 ${Number(quality.score || 0)}/100`,
      quality.coverage ? `覆盖 ${covered}/${required}` : "",
    ].filter(Boolean) : [];
    const qualityStatusClass = ["fail", "warn", "unverified"].includes(quality?.status)
      ? quality.status : "";
    const qualityDetails = quality
      ? `<details class="th-artifact-quality ${qualityStatusClass}" data-artifact-quality>
          <summary><span class="th-artifact-quality-facts">${qualityFacts.map(fact => `<span>${esc(fact)}</span>`).join("")}</span><span class="th-artifact-quality-action">验收详情</span></summary>
          ${qualityBlockHtml(quality, runId, { headless: true })}
        </details>`
      : `<p class="th-artifact-state-note">尚未检查 · 未生成质量报告</p>`;
    return `<section class="th-artifact-state" data-artifact-state="unverified">
      <div class="th-artifact-state-head">
        <span class="th-artifact-state-kicker">产物状态</span>
        <b>${changes.length ? "文件已写入，未验收" : "文件未写入，未验收"}</b>
      </div>
      <p class="th-artifact-state-note">运行未完成；文件只写入隔离副本，当前产物尚未验收。</p>
      ${goalStatusHtml(goal, { compact: true })}
      ${files ? `<div class="th-artifact-files">${files}${more}</div>` : ""}
      ${qualityDetails}
    </section>`;
  }

  return { projectAttachBody, projectComposerHtml, projectContextHtml, projectTabsHtml, projectOutcomeHtml, projectResultHtml, projectFilesHtml, projectDeliveryHtml, capabilityDeliveryHtml, projectArtifactStateHtml, diffHtml };
}

export function projectDraftRows(project) {
  if (!project.path.trim()) return "";
  return `<div class="intake-row"><span>项目</span><b>${esc(project.path.split("/").pop() || "本地项目")}</b><span class="intake-scale-note">${esc(project.path)} · 只改隔离副本</span></div>
    <div class="intake-row"><span>验证</span><b>${esc(project.verification || "未填写")}</b><span class="intake-scale-note">最终由 Runtime 独立复跑</span></div>`;
}
