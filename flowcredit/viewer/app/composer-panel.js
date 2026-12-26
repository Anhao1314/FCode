"use strict";

/* Composer 的两个浮层面（自 app.js 拆分切片 4c 迁入）：
 *
 * 1. 模型与思考强度选择器——本模块**独占** #work-model-menu（委托模型 +
 *    思考强度，数据来自服务端枚举）；对话模式的 #chat-model-menu 归
 *    chat-config.js。S1 分态后不存在共节点覆写。徽章按语境三画家：
 *    运行中只读显示实际模型 / 对话模式显示对话模型 / 空闲显示委托模型。
 * 2. “+”附加面板——真实委托输入：模板、本地项目、来源 URL / 语料选择、
 *    工具注册表（含 MCP 导入）、预算微调。手风琴单开，收起带 150ms 动画。
 *
 * 状态本体（attach/modelChoice/chatModelChoice/chat）按引用注入，
 * let 型目录（health/templates/tplKey/modelCatalog/modelBudget/chatModels）
 * 经 getter 注入。
 */

import { esc, num } from "../core/format.js";
import { chatEffortLabel } from "./chat-config.js";
import { parseVerificationCommand } from "./project-work.js";

export function createComposerPanel(deps) {
  const d = deps;

  /* ------------------------------------------ 模型与思考强度选择器 */

  function saveModelChoice() {
    localStorage.setItem("fa.model", JSON.stringify(d.getModelChoice()));
  }

  function adoptDefaultWorkModel(defaultKey) {
    const modelChoice = d.getModelChoice();
    const catalog = d.getModelCatalog();
    const preferred = catalog.find(model => model.key === defaultKey && model.available);
    // The host default wins only while the operator has not chosen a model.
    // After that, a deliberate choice is never silently overwritten.
    if (!modelChoice.touched && preferred && preferred.key !== modelChoice.key) {
      modelChoice.key = preferred.key;
      saveModelChoice();
      paintModelBadge();
      return;
    }
    if (catalog.some(model => model.key === modelChoice.key && model.available)) return;
    // A stored choice can outlive its provider (key removed, provider
    // disabled). Never leave the composer pointing at a model the server
    // would reject: fall back to the first available non-mock provider.
    const entry = catalog.find(model => model.key !== "mock" && model.available)
      || catalog.find(model => model.available);
    if (!entry || modelChoice.key === entry.key) return;
    modelChoice.key = entry.key;
    saveModelChoice();
    paintModelBadge();
  }

  function liveRunEffortLabel(trace) {
    const rounds = (trace || {}).rounds || [];
    for (let i = rounds.length - 1; i >= 0; i--) {
      const effort = ((rounds[i].receipt || {}).metadata || {}).reasoning_effort;
      if (effort && d.EFFORT_LABEL[effort]) return d.EFFORT_LABEL[effort];
    }
    return "";
  }

  function paintModelBadge() {
    const labelEl = document.getElementById("model-label");
    const btn = document.getElementById("model-btn");
    paintModeToggles();
    if (!labelEl || !btn) return;
    const usesChat = d.isChatModelContext?.() || d.chat.active;
    btn.setAttribute("aria-controls", usesChat ? "chat-model-menu" : "work-model-menu");
    if (usesChat) return paintChatModelBadge(labelEl, btn);
    const s = d.activeSession();
    if (s && s.running && !s.finished) return paintRunModelBadge(labelEl, btn, s);
    paintWorkModelBadge(labelEl, btn);
  }

  /* 执行模式开关的点亮态（Fast / 电脑），以及「+」按钮上的模式徽章。
     Fast 默认开、电脑默认关：只有偏离默认时徽章才出现，工具栏保持干净。 */
  function paintModeToggles() {
    const fastBtn = document.getElementById("fast-btn");
    if (fastBtn) {
      const on = d.getFastMode();
      fastBtn.classList.toggle("on", on);
      fastBtn.setAttribute("aria-pressed", on ? "true" : "false");
    }
    const computerBtn = document.getElementById("computer-btn");
    if (computerBtn) {
      const on = d.getComputerUseMode();
      computerBtn.classList.toggle("on", on);
      computerBtn.setAttribute("aria-pressed", on ? "true" : "false");
    }
    const visionBtn = document.getElementById("vision-btn");
    if (visionBtn) {
      const on = d.getVisionMode();
      visionBtn.classList.toggle("on", on);
      visionBtn.setAttribute("aria-pressed", on ? "true" : "false");
    }
    const badge = document.getElementById("composer-mode-badge");
    if (badge) {
      const marks = [];
      if (!d.getFastMode()) marks.push("逐步");
      if (d.getComputerUseMode()) marks.push("电脑");
      if (d.getVisionMode()) marks.push("视觉");
      badge.textContent = marks.join("·");
      badge.hidden = marks.length === 0;
      const plus = document.getElementById("composer-open");
      if (plus) plus.title = marks.length
        ? `添加内容 · ${marks.join(" · ")}`
        : "添加内容 · Fast 开 · 电脑关 · 视觉关";
    }
  }

  /* 运行中：徽章只读显示会话实际使用的模型与思考强度。 */
  function paintRunModelBadge(labelEl, btn, s) {
    const label = d.sessionModelLabel(s) || "运行中";
    const effort = liveRunEffortLabel(s.trace);
    labelEl.textContent = `${label}${effort ? " · " + effort : ""}`;
    btn.classList.add("readonly");
    btn.title = "当前运行实际使用的模型（只读）；选择器只对新委托生效";
  }

  /* 对话模式：徽章显示对话模型（chat-model-menu 的选择结果）。 */
  function paintChatModelBadge(labelEl, btn) {
    btn.classList.remove("readonly");
    const chatModels = d.getChatModels();
    const chatModelChoice = d.chatModelChoice;
    if (chatModels.length && chatModelChoice.key !== "mock"
        && !chatModels.some(m => m.key === chatModelChoice.key && m.available)) {
      chatModelChoice.key = "mock";
      d.saveChatModelChoice();
    }
    const chatEntry = chatModels.find(m => m.key === chatModelChoice.key)
      || chatModels.find(m => m.key === "mock");
    const effort = chatEntry?.available && chatEntry.supportsEffort ? chatEffortLabel(chatModelChoice.effort) : "";
    labelEl.textContent = !chatEntry || chatEntry.key === "mock"
      ? "offline-mock"
      : [chatEntry.model || chatEntry.label, effort].filter(Boolean).join(" · ");
    btn.title = "选择对话模型与思考强度；在设置页填写 API 配置";
  }

  /* 空闲工作态：徽章显示委托模型与思考强度（work-model-menu 的选择结果）。 */
  function paintWorkModelBadge(labelEl, btn) {
    btn.classList.remove("readonly");
    const health = d.getHealth();
    if (!health || !health.live) {
      labelEl.textContent = "未连接 runtime";
      btn.title = "静态回放模式：composer 已整体禁用";
      return;
    }
    const modelChoice = d.getModelChoice();
    const modelCatalog = d.getModelCatalog();
    if (modelChoice.key !== "mock" && !modelCatalog.some(m => m.key === modelChoice.key && m.available)) {
      // 记忆的选择已不可用：回到 mock（菜单里保留 reason 供查看）
      modelChoice.key = "mock";
      saveModelChoice();
    }
    const entry = modelCatalog.find(m => m.key === modelChoice.key);
    labelEl.textContent = !entry || entry.key === "mock"
      ? "offline-mock"
      : `${entry.model}${entry.supportsEffort ? " · " + (d.EFFORT_LABEL[modelChoice.effort] || "中") : ""}`;
    btn.title = "选择模型与思考强度";
  }

  /* ------------------------------------------ “+”附加面板 */

  /* 通用委托模板（general-work）：附加面板换成“来源 URL”，不显示财务语料 */
  function isGeneralTemplate() {
    const tpl = d.getTemplates().find(t => t.key === d.getTplKey());
    return !!(tpl && tpl.module && tpl.module !== "finance-research");
  }

  function effectiveDraftBudget() {
    const template = d.getTemplates().find(t => t.key === d.getTplKey()) || {};
    if (isGeneralTemplate() && d.attach.project.path.trim()) {
      // 预览必须与实际执行一致：fast 信封(60/300/3M/1.2M)与严格信封不同，
      // 且 fast 不做价格折算收缩（服务端是单一事实源）。
      if (d.getFastMode()) {
        return { max_calls: 60, max_reads: 300, max_cost_microusd: 3_000_000, max_tokens: 1_200_000 };
      }
      return { max_calls: 40, max_reads: 160, max_cost_microusd: 1_000_000, max_tokens: 300_000 };
    }
    const entry = (d.getModelBudget().models || []).find(m => m.key === d.getModelChoice().key);
    return (entry && entry.budget) || template.limits || {};
  }

  function renderAttachPanel() {
    const panel = document.getElementById("attach-panel");
    const box = document.getElementById("composer-box");
    if (!panel) return;
    const btn = document.getElementById("composer-open");
    if (btn) {
      btn.classList.toggle("open", d.attach.open);
      btn.setAttribute("aria-expanded", d.attach.open ? "true" : "false");
      btn.title = d.attach.open ? "收起添加内容" : "添加内容";
    }
    box?.classList.toggle("open-attach", d.attach.open);
    if (d.attach.open) {
      clearTimeout(Number(panel.dataset.closeTimer || 0));
      panel.classList.remove("closing");
      panel.hidden = false;
    } else if (!panel.hidden) {
      // × 收起：先播 150ms 连体段收起动画，再真正 display:none
      clearTimeout(Number(panel.dataset.closeTimer || 0));
      panel.classList.add("closing");
      panel.dataset.closeTimer = String(setTimeout(() => {
        panel.hidden = true;
        panel.classList.remove("closing");
      }, 150));
      return;
    } else {
      return;
    }

    const limits = effectiveDraftBudget();
    const budget = d.attach.budget || {
      maxCalls: limits.max_calls || 0,
      maxReads: limits.max_reads || 0,
      maxCostMicrousd: limits.max_cost_microusd || 0,
    };
    const raised = d.attach.budget && (
      budget.maxCalls > (limits.max_calls || 0)
      || budget.maxReads > (limits.max_reads || 0)
      || budget.maxCostMicrousd > (limits.max_cost_microusd || 0)
    );
    const general = isGeneralTemplate();
    const sourceRows = d.attach.sources.map((url, index) => `
      <div class="attach-source">
        <span class="src-index">${index + 1}</span>
        <span class="src-url">${esc(url)}</span>
        <button class="src-remove" data-attach-source-remove="${index}" title="移除此来源">×</button>
      </div>`).join("");
    const sourcesGroup = `
      <section class="attach-group">
        <header><span>资料来源（URL）</span><span class="attach-note">${d.attach.sources.length}/5 · fetch_url 仅访问这些地址</span></header>
        ${sourceRows || '<div class="attach-empty">调研模式需要来源；脚本模式（"写脚本并运行"）可留空</div>'}
        ${d.attach.sources.length < 5 ? `
        <div class="attach-source-add">
          <input type="url" placeholder="https://example.com/page" data-attach-source-input value="${esc(d.attach.sourcesDraft)}">
          <button data-attach-source-add>添加</button>
        </div>` : ""}
        <div class="attach-rule">SSRF 防护在工具实现内强制：私网/环回地址一律拒绝，解析后校验实际连接 IP</div>
      </section>`;
    const mcpServers = d.attach.mcp.servers || [];
    const mcpGroup = mcpServers.length ? `
      <section class="attach-group">
        <header><span>MCP 导入</span><span class="attach-note">${mcpServers.filter(x => x.connected).length}/${mcpServers.length} 个 server 在线</span></header>
        ${mcpServers.map(server => `
          <div class="attach-tool">
            <div class="tool-line">
              <span class="name">${esc(server.server)}</span>
              <span class="effect">${server.connected ? `${server.tools.length} 工具` : "不可用"}</span>
            </div>
            <div class="summary">${server.connected
              ? esc(server.tools.join("  ·  ") || "无已导入工具")
              : esc(server.reason || "未连接")}</div>
            ${(server.refused || []).length ? `<div class="params">拒收 ${server.refused.length} 个：${esc(server.refused.map(r => r.tool).join(", "))}</div>` : ""}
          </div>`).join("")}
        <div class="attach-rule">导入即注册：门控/预算/收据同等生效；未标 readonly 的都过审批</div>
      </section>` : "";
    const docs = d.attach.corpus.map(doc => `
      <label class="attach-doc${d.attach.scope.has(doc.id) ? " checked" : ""}">
        <input type="checkbox" data-attach-doc="${esc(doc.id)}"${d.attach.scope.has(doc.id) ? " checked" : ""}>
        <span class="doc-name">${esc(doc.title)}</span>
        <span class="doc-kind">${esc(doc.kind)}</span>
        <span class="doc-period">${esc(doc.period)}</span>
      </label>`).join("");
    const tools = d.attach.tools.map(tool => {
      const required = Object.entries(tool.parameters || {})
        .filter(([, schema]) => schema && schema.required)
        .map(([name]) => name)
        .join(", ");
      return `<div class="attach-tool">
        <div class="tool-line"><span class="name">${esc(tool.name)}</span><span class="effect">${esc(tool.effect)}</span></div>
        <div class="summary">${esc(tool.summary)}</div>
        ${required ? `<div class="params">必填：${esc(required)}</div>` : '<div class="params">无必填参数</div>'}
      </div>`;
    }).join("");
    const tplKey = d.getTplKey();
    const tplItems = d.templateGroups().map(group =>
      group.items.map(t => `
        <button class="attach-tpl${t.key === tplKey ? " active" : ""}" data-attach-tpl="${esc(t.key)}">
          <span class="t">${esc(t.title.split("：")[0])}</span>
          <span class="d">${esc(t.story)}</span>
          ${t.key === tplKey ? '<span class="tick">✓ 当前</span>' : ""}
        </button>`).join("")
    ).join("");
    const curTpl = String((d.getTemplates().find(t => t.key === tplKey) || {}).title || tplKey).split("：")[0];
    const groups = [
      { key: "tpl", label: "委托模板", note: "决定授权、预算与故障注入",
        summary: esc(curTpl),
        body: `<div class="attach-tpls">${tplItems}</div>` },
      ...(general ? [{ key: "project", label: "本地项目 / 修 Bug", note: "真实仓库的隔离副本",
        summary: d.attach.project.path.trim() ? d.attach.project.path.trim().split("/").pop() : "未选择",
        body: d.projectWork.projectAttachBody(d.attach.project) }] : []),
      general
        ? { key: "sources", label: "外部来源", note: "fetch_url 可访问",
            summary: d.attach.sources.length ? `${d.attach.sources.length} 个来源` : "未添加",
            body: sourcesGroup }
        : { key: "sources", label: "资料选择", note: "不选 = 全语料（默认）",
            summary: d.attach.scope.size ? `已限定 ${d.attach.scope.size} 份` : "全语料（默认）",
            body: `<div class="attach-docs">${docs || '<div class="attach-empty">正在读取语料库…</div>'}</div>`
              + (d.attach.scope.size ? `<div class="attach-selected">已限定 ${d.attach.scope.size} 份：任务创建后读取范围真实受限</div>` : "") },
      { key: "tools", label: "工具注册表", note: "全部经门控与预算",
        summary: `${d.attach.tools.length} 个已注册工具`,
        body: `<div class="attach-tools">${tools || '<div class="attach-empty">正在读取注册表…</div>'}</div>${general ? mcpGroup : ""}<div class="attach-rule">工具由主机注册；任何调用须经门控与预算</div>` },
      { key: "budget", label: "预算微调", note: raised ? "已上调" : "默认 = 按模型价格适配的调用容量",
        summary: `${budget.maxCalls} calls · ${budget.maxReads} reads · ${num(budget.maxCostMicrousd)} µ`,
        body: `<div class="attach-budget">
          <label>calls <input type="number" min="1" inputmode="numeric" data-attach-budget="maxCalls" value="${Number(budget.maxCalls)}"></label>
          <label>reads <input type="number" min="1" inputmode="numeric" data-attach-budget="maxReads" value="${Number(budget.maxReads)}"></label>
          <label>µUSD <input type="number" min="1" inputmode="numeric" data-attach-budget="maxCostMicrousd" value="${Number(budget.maxCostMicrousd)}"></label>
        </div>
        <div class="attach-warning${raised ? " on" : ""}">${raised ? "上调将放宽治理上限；实际计费仍以收据为准" : "下调立即收紧；实际计费仍以收据为准"}</div>` },
    ];
    // 手风琴：四组默认收成单行摘要（当前配置一览），单开展开——对齐 kimi 的
    // 空间纪律：+ 菜单只占浮层，从不占据页面流。从「添加内容」进入时加一条
    // 返回入口，保持「入口四分类 → 详情」的两层关系可逆。
    const head = d.attach.fromMenu
      ? `<div class="attach-head"><button type="button" class="attach-back" data-attach-back>‹ 添加内容</button><span class="attach-head-note">本次委托</span></div>`
      : "";
    const modes = `
      <div class="attach-modes">
        <div class="attach-mode">
          <div class="mode-text">
            <span class="mode-name">Fast 快速模式</span>
            <span class="mode-desc">一轮多动作 · 原生工具调用 · 免逐步审批 · 项目走隔离副本 · 预算封底放大</span>
          </div>
          <button type="button" class="mode-switch${d.getFastMode() ? " on" : ""}" id="fast-btn"
            aria-pressed="${d.getFastMode()}" title="关闭后恢复逐步审批与单动作">
            <span class="knob"></span><span class="mode-state">${d.getFastMode() ? "开" : "关"}</span>
          </button>
        </div>
        <div class="attach-mode">
          <div class="mode-text">
            <span class="mode-name">电脑使用</span>
            <span class="mode-desc">允许本任务申请桌面 App / 外部浏览器控制；会话范围仍需你批准，默认关闭</span>
          </div>
          <button type="button" class="mode-switch${d.getComputerUseMode() ? " on" : ""}" id="computer-btn"
            aria-pressed="${d.getComputerUseMode()}" title="开启只代表允许申请；真正的授权来自会话审批">
            <span class="knob"></span><span class="mode-state">${d.getComputerUseMode() ? "开" : "关"}</span>
          </button>
        </div>
        <div class="attach-mode">
          <div class="mode-text">
            <span class="mode-name">视觉检查</span>
            <span class="mode-desc">截图发送到设置页配置的视觉模型，按图计费；默认关闭</span>
          </div>
          <button type="button" class="mode-switch${d.getVisionMode() ? " on" : ""}" id="vision-btn"
            aria-pressed="${d.getVisionMode()}" title="开启后本任务的截图会发送到视觉模型端点">
            <span class="knob"></span><span class="mode-state">${d.getVisionMode() ? "开" : "关"}</span>
          </button>
        </div>
      </div>`;
    const html = head + modes + groups.map(g => {
      const open = d.attach.openGroup === g.key;
      return `<section class="attach-group${open ? " open" : ""}">
        <button class="attach-sum" data-attach-sum="${g.key}" aria-expanded="${open}">
          <span class="sum-label">${esc(g.label)}</span>
          <span class="sum-value">${g.summary}</span>
          <span class="chev">${open ? "▾" : "▸"}</span>
        </button>
        ${open ? `<div class="attach-body">${g.body}</div>` : ""}
      </section>`;
    }).join("");
    // A late catalog refresh must not detach a live URL editor (including
    // during IME composition or between pointerdown and click).
    const current = panel.querySelector(".attach-source-add");
    if (current && general && d.attach.openGroup === "sources"
        && panel.sourceRows === sourceRows && panel.sourceTemplate === tplKey) {
      const template = document.createElement("template");
      template.innerHTML = html;
      const group = current.closest(".attach-group.open");
      const incoming = template.content.querySelector(".attach-group.open");
      if (group?.parentElement === panel && incoming?.querySelector(".attach-source-add")) {
        while (group.previousSibling) group.previousSibling.remove();
        while (group.nextSibling) group.nextSibling.remove();
        while (incoming.previousSibling) group.before(template.content.firstChild);
        while (incoming.nextSibling) group.after(template.content.lastChild);
        return;
      }
    }
    panel.sourceRows = sourceRows;
    panel.sourceTemplate = tplKey;
    panel.innerHTML = html;
  }

  async function refreshAttachData() {
    const health = d.getHealth();
    const tplKey = d.getTplKey();
    if (!health || !health.live || !tplKey) return;
    const key = tplKey;
    const jobs = [];
    const modelBudget = d.getModelBudget();
    if (modelBudget.template !== key || !modelBudget.models) {
      jobs.push(d.fetchImpl(`/api/models?template=${encodeURIComponent(key)}`, { cache: "no-store" })
        .then(r => r.ok ? r.json() : null)
        .then(data => {
          if (data && Array.isArray(data.models) && d.getTplKey() === key) {
            d.setModelBudget({ template: key, models: data.models });
          }
        }).catch(() => {}));
    }
    if (d.attach.loadedTemplate !== key || !d.attach.corpus.length || !d.attach.tools.length) {
      jobs.push(Promise.all([
        d.fetchImpl(`/api/corpus?template=${encodeURIComponent(key)}`, { cache: "no-store" }).then(r => r.ok ? r.json() : null).catch(() => null),
        d.fetchImpl(`/api/templates/${encodeURIComponent(key)}/tools`, { cache: "no-store" }).then(r => r.ok ? r.json() : null).catch(() => null),
      ]).then(([corpus, tools]) => {
        if (d.getTplKey() !== key) return;
        d.attach.corpus = corpus && Array.isArray(corpus.documents) ? corpus.documents : [];
        d.attach.tools = tools && Array.isArray(tools.tools) ? tools.tools : [];
        const ids = new Set(d.attach.corpus.map(doc => doc.id));
        d.attach.scope = new Set([...d.attach.scope].filter(id => ids.has(id)));
        d.attach.loadedTemplate = key;
      }));
    }
    const generalNow = d.getTemplates().find(t => t.key === key);
    if (generalNow && generalNow.module && generalNow.module !== "finance-research" && !d.attach.mcp.loaded) {
      jobs.push(d.fetchImpl("/api/mcp", { cache: "no-store" })
        .then(r => r.ok ? r.json() : null)
        .then(data => {
          if (data && Array.isArray(data.servers)) d.attach.mcp = { servers: data.servers, loaded: true };
        }).catch(() => { d.attach.mcp.loaded = true; }));
    }
    await Promise.all(jobs);
    // 异步重绘落在指针交互之间会吞掉进行中的点击：挂起，mouseup 后补发
    if (d.attach.open) {
      if (window.__pointerBusy?.()) window.__markPendingChromeRepaint?.();
      else renderAttachPanel();
    }
    if (d.getIntake().active) d.renderIntake();
  }

  function readAttachBudgetInputs() {
    const values = {};
    document.querySelectorAll("[data-attach-budget]").forEach(input => {
      values[input.dataset.attachBudget] = Number(input.value);
    });
    if (!values.maxCalls || !values.maxReads || !values.maxCostMicrousd) return;
    d.attach.budget = {
      maxCalls: values.maxCalls,
      maxReads: values.maxReads,
      maxCostMicrousd: values.maxCostMicrousd,
    };
    const raised = d.attach.budget.maxCalls > effectiveDraftBudget().max_calls
      || d.attach.budget.maxReads > effectiveDraftBudget().max_reads
      || d.attach.budget.maxCostMicrousd > effectiveDraftBudget().max_cost_microusd;
    const warning = document.querySelector(".attach-warning");
    if (warning) {
      warning.classList.toggle("on", raised);
      warning.textContent = raised
        ? "上调将放宽治理上限；实际计费仍以收据为准"
        : "下调立即收紧；实际计费仍以收据为准";
    }
  }

  function delegationSpecExtras() {
    const spec = {};
    if (isGeneralTemplate()) {
      // Fast（默认开）：一轮多动作 + 原生工具调用 + 免逐步审批；
      // 服务端据此走 worktree/信封/批量协议。关闭 = 严格路径。
      if (d.getFastMode()) spec.fast = true;
      if (d.getComputerUseMode()) spec.computerUse = true;
      if (d.getVisionMode()) spec.vision = true;
      if (d.attach.sources.length) spec.sources = [...d.attach.sources];
      if (d.attach.project.path.trim()) {
        const verification = parseVerificationCommand(d.attach.project.verification);
        if (!verification) throw new Error("请填写项目独立验证命令，例如 pytest -q");
        spec.mode = "open";
        spec.project = { path: d.attach.project.path.trim() };
        if (d.attach.project.projectId) {
          // Work 项目身份：服务端据此把 run 归到项目，并复核路径/验证命令。
          spec.project_id = d.attach.project.projectId;
        }
        spec.verification = verification;
        spec.reportPath = "FCODE_RESULT.md";
      }
    } else {
      const allIds = new Set(d.attach.corpus.map(doc => doc.id));
      if (d.attach.scope.size && d.attach.scope.size !== allIds.size) {
        spec.scope = [...d.attach.scope];
      }
    }
    if (d.attach.budget) {
      spec.budget = { ...d.attach.budget };
    } else if (isGeneralTemplate() && d.attach.project.path.trim()) {
      // 项目模式:草稿预览的预算必须与实际执行一致(真实踩过 24 vs 8)
      const draft = effectiveDraftBudget();
      if (draft && draft.max_calls) {
        spec.budget = {
          maxCalls: draft.max_calls,
          maxReads: draft.max_reads,
          maxCostMicrousd: draft.max_cost_microusd,
          ...(draft.max_tokens ? { maxTokens: draft.max_tokens } : {}),
        };
      }
    }
    return spec;
  }

  /* 模型浮层跟随徽章，优先向上展开。短视口使用空间较多的一侧并滚动。 */
  function placeModelMenu(menu = document.getElementById("work-model-menu")) {
    if (!menu) return;
    const btn = document.getElementById("model-btn");
    if (!btn) return;
    const chip = btn.getBoundingClientRect();
    if (!chip.width) return;
    const margin = 12;
    const gap = 8;
    const preferred = menu.id === "chat-model-menu" ? 300 : 260;
    const width = Math.max(0, Math.min(preferred, window.innerWidth - margin * 2));
    const left = Math.max(margin, Math.min(chip.right - width, window.innerWidth - margin - width));
    const topAnchor = Math.min(window.innerHeight - margin, Math.max(margin, chip.top));
    const bottomAnchor = Math.min(window.innerHeight - margin, Math.max(margin, chip.bottom));
    const above = Math.max(0, topAnchor - gap - margin);
    const below = Math.max(0, window.innerHeight - bottomAnchor - gap - margin);
    // Fit the available space rather than imposing a minimum height that
    // can extend beyond a short viewport. Keep the existing body portal.
    const upward = above >= Math.min(200, below) || above >= below;
    menu.style.position = "fixed";
    menu.style.left = `${left}px`;
    menu.style.right = "auto";
    menu.style.width = `${width}px`;
    menu.style.zIndex = "200";
    menu.style.overflowY = "auto";
    menu.style.overscrollBehavior = "contain";
    menu.classList.toggle("drop-down", !upward);
    menu.style.maxHeight = `${upward ? above : below}px`;
    menu.style.top = upward ? "auto" : `${bottomAnchor + gap}px`;
    menu.style.bottom = upward ? `${window.innerHeight - topAnchor + gap}px` : "auto";
  }

  function renderModelMenu() {
    const menu = document.getElementById("work-model-menu");
    if (!menu) return;
    const modelCatalog = d.getModelCatalog();
    const modelChoice = d.getModelChoice();
    // 卡片只列「设置 > 模型与工具」里配好的模型：available 由服务端按
    // chat-config.json + 环境变量算出，没配的端点不再占行（要配就点下面的
    // 「管理模型配置…」）。唯一例外是记忆里选中的模型刚变成不可用——保留
    // 一行写明原因，免得芯片和卡片对不上。
    const rows = modelCatalog.filter(m => m.available || m.key === modelChoice.key);
    const items = rows.map(m => {
      const current = m.available && m.key === modelChoice.key;
      // 标题与芯片同源（芯片显示 entry.model，mock 固定 offline-mock），
      // 描述行写设置里的显示名称——自定义端点的「显示名称」就来自那里。
      const title = m.key === "mock" ? "offline-mock" : m.model;
      const label = String(m.label || "");
      const kindDesc = m.kind === "local"
        ? (label && label !== "本地模型" ? `本地模型 · ${label}` : "本地模型 · 本机推理")
        : label;
      const desc = !m.available ? esc(m.reason)
        : m.key === "mock" ? "离线确定性 mock · 演示与回归"
        : esc(kindDesc) + (m.supportsEffort ? " · 支持思考强度" : "");
      return `<button class="tpl-item model-item model-option${current ? " active" : ""}${m.available ? "" : " disabled"}" data-model-pick="${esc(m.key)}" aria-pressed="${current}"${m.available ? "" : " disabled"}>
        <span class="t model-option-main">
          <span class="model-option-title-row"><span class="model-option-title">${esc(title)}</span>${current ? '<span class="model-option-tag">当前</span>' : ""}</span>
          <span class="d model-option-desc">${desc}</span>
        </span>
      </button>`;
    }).join("");
    // 思考强度块对"当前选中的模型"生效——菜单数据源是服务端枚举的
    // provider 清单，任何 supportsEffort 的条目（kimi 或主机声明的端点）
    // 选中时都能调档，不再写死单一 provider。
    const selected = modelCatalog.find(m => m.key === modelChoice.key);
    // Thinking effort belongs only to the selected model. Showing another
    // provider's effort control while DeepSeek/mock is selected is misleading:
    // choosing it would silently switch the model.
    const effortHost = selected && selected.available && selected.supportsEffort
      ? selected : null;
    const effortBlock = effortHost ? `<div class="model-effort">
      <button class="me-head thinking-trigger" type="button" data-effort-toggle aria-expanded="false"><span>思考强度${effortHost.key !== modelChoice.key ? ` · ${esc(effortHost.label)}` : ""}</span><span class="thinking-trigger-right"><span class="me-value">${esc(d.EFFORT_LABEL[modelChoice.effort] || "中")}</span><span class="me-chev" aria-hidden="true">›</span></span></button>
      <div class="me-opts">${d.EFFORT_LEVELS.map(level =>
        `<button class="me-opt thinking-option${modelChoice.key === effortHost.key && modelChoice.effort === level ? " active" : ""}" data-effort-pick="${level}" data-effort-model="${esc(effortHost.key)}" aria-pressed="${modelChoice.key === effortHost.key && modelChoice.effort === level}">${d.EFFORT_LABEL[level]}</button>`
      ).join("")}</div>
    </div>` : "";
    // 设置入口与对话菜单同构：卡片本身就是「设置里那份模型配置」的选择面。
    const settingsAction = `<button class="model-menu-action" type="button" data-model-settings><span>管理模型配置…</span><span class="me-chev" aria-hidden="true">›</span></button>`;
    // If no remote provider is configured, say which ones are missing instead
    // of hiding them without explanation (a fresh preview config otherwise
    // makes the menu look like the provider was never supported).
    const unavailable = modelCatalog.filter(m => m.key !== "mock" && !m.available);
    const setupHint = unavailable.length && !modelCatalog.some(m => m.key !== "mock" && m.available)
      ? `<div class="tpl-note model-setup-hint" data-model-setup-hint>云端模型未配置：${unavailable.map(m => esc(m.label || m.key)).join(" / ")} 暂无可用项；打开「管理模型配置…」填写 API Key 与价格后即可选择</div>`
      : "";
    // Kimi 的模型卡片没有标题行：芯片已经写着当前模型，行本身自解释。
    // 「对新任务生效」这条承诺并进脚注，不丢语义。
    menu.innerHTML = items
      + `<div class="model-menu-divider" role="separator"></div>` + effortBlock + settingsAction
      + setupHint
      + `<div class="tpl-note">对新任务生效 · 模型由操作者选择；门控 / 预算 / 审计对任何模型同等生效</div>`;
    if (!menu.hidden) placeModelMenu();
  }

  return {
    saveModelChoice, adoptDefaultWorkModel, liveRunEffortLabel, paintModelBadge,
    isGeneralTemplate, effectiveDraftBudget, renderAttachPanel, refreshAttachData,
    readAttachBudgetInputs, delegationSpecExtras, placeModelMenu, renderModelMenu,
  };
}
