"use strict";

const CHAT_EFFORT_OPTIONS = ["medium", "high"];

export function chatEffortLabel(effort) {
  return effort === "high" ? "极致" : "标准";
}

/* 对话模型目录与 Provider 设置；主应用通过访问器共享最新配置。 */
export function createChatConfig(deps) {
  const {
    esc, num, chat, chatModelChoice, saveChatModelChoice, paintModelBadge, toast,
    adoptDefaultWorkModel,
    getHealth, getChatModels, setChatModels, getChatConfig, setChatConfig,
    getChatConfigSource, setChatConfigSource, getChatModelTouched, getWorkModelChoice,
  } = deps;
  const CHATCFG_FIELDS = {
    kimi: [
      ["model", "模型", "kimi-k2.6"], ["api_key", "API Key", ""],
      ["input_price_microusd_per_mtok", "输入价 µUSD/MTok", "950000"],
      ["output_price_microusd_per_mtok", "输出价 µUSD/MTok", "4000000"],
      ["price_as_of", "价格日期（YYYY-MM-DD）", "2026-10-25"],
      ["price_source", "价格来源", "moonshot-cn-published"],
      ["min_interval_seconds", "最小间隔（秒）", "22"], ["max_completion_tokens", "最大补全 tokens", "2048"],
    ],
    deepseek: [
      ["model", "模型", "deepseek-chat"], ["api_key", "API Key", ""],
      ["input_price_microusd_per_mtok", "输入价 µUSD/MTok", ""],
      ["output_price_microusd_per_mtok", "输出价 µUSD/MTok", ""],
      ["price_as_of", "价格日期（YYYY-MM-DD）", ""], ["price_source", "价格来源", ""],
      ["min_interval_seconds", "最小间隔（秒）", "0"], ["max_completion_tokens", "最大补全 tokens", "2048"],
    ],
    local: [
      ["label", "显示名称", "本地模型"],
      ["base_url", "端点（OpenAI 兼容）", "http://127.0.0.1:11434/v1"],
      ["model", "模型", "fcode-qwen3-4b"], ["api_key", "API Key（可选）", ""],
      ["max_completion_tokens", "最大补全 tokens", "2048"],
      ["supports_effort", "支持思考强度（1/0）", "0"],
      ["completion_field", "补全字段", "max_tokens"],
      ["temperature_mode", "温度模式", "send-configured"],
      ["json_mode", "严格 JSON（1/0）", "1"],
    ],
  };

  /* 新增自定义模型的表单字段。两种来源共用一张表单：
     api = API 厂商（云端 OpenAI 兼容端点，Key/模型/价格审计字段必填）；
     local = 本地模型（Ollama / LM Studio / vLLM，免 Key、零计费）。
     价格审计字段是后端合同：免费端点显式 0 价格 + not-applicable /
     operator-declared（本地模型自动记 local-not-billed），否则 Work 侧
     会认为配置不完整并拒绝构造 provider。 */
  const ADD_FIELDS = [
    ["key", "端点 Key（ASCII 字母数字）", "myendpoint"],
    ["label", "显示名称", ""],
    ["base_url", "Base URL（OpenAI 兼容）", "http://127.0.0.1:8080/v1"],
    ["model", "模型", ""],
    ["api_key", "API Key（可选）", ""],
    ["input_price_microusd_per_mtok", "输入价 µUSD/MTok", "0"],
    ["output_price_microusd_per_mtok", "输出价 µUSD/MTok", "0"],
    ["price_as_of", "价格日期 / 不适用说明", "not-applicable"],
    ["price_source", "价格来源", "operator-declared"],
    ["min_interval_seconds", "最小间隔（秒）", "0"],
    ["max_completion_tokens", "最大补全 tokens", "2048"],
    ["supports_effort", "支持思考强度（1/0）", "0"],
    ["completion_field", "补全字段（max_tokens / max_completion_tokens）", "max_completion_tokens"],
    ["temperature_mode", "温度模式（send-configured / omit-unless-pinned / pin-zero）", "send-configured"],
    ["json_mode", "严格 JSON（1/0）", "1"],
    /* ZCode 模型元数据：上下文窗口、最大输出与能力开关（后端 update_config 均接受）。 */
    ["max_context_tokens", "上下文窗口（tokens）", "200000"],
    ["max_output_tokens", "最大输出 tokens（0=默认）", "0"],
    ["supports_tools", "支持工具调用（1/0）", "1"],
    ["supports_parallel_tools", "支持并行工具（1/0）", "0"],
    ["supports_reasoning", "支持推理内容（1/0）", "0"],
    ["reasoning_field", "推理字段名", "reasoning_content"],
    ["stream", "流式输出（1/0）", "1"],
  ];
  const ADD_DEFAULTS = Object.fromEntries(ADD_FIELDS.map(([name, , placeholder]) => [name, placeholder]));
  const RESERVED_PROVIDER_KEYS = ["mock", "kimi", "deepseek", "local", "vision"];
  const PRICE_FIELD_NAMES = new Set([
    "input_price_microusd_per_mtok", "output_price_microusd_per_mtok", "price_as_of", "price_source",
  ]);
  const ADVANCED_FIELD_NAMES = new Set(["completion_field", "temperature_mode", "json_mode"]);
  /* ZCode 供应商详情把配置拆成三组：连接（端点/密钥/模型）、计费与审计、
     模型能力（上下文窗口、输出上限、工具/推理/流式开关）。 */
  const CONNECTION_FIELD_NAMES = new Set(["kind", "label", "base_url", "model", "api_key", "key"]);
  const CAPABILITY_FIELD_NAMES = new Set([
    "max_completion_tokens", "max_context_tokens", "max_output_tokens",
    "supports_tools", "supports_parallel_tools", "supports_reasoning", "supports_effort",
    "reasoning_field", "stream", "min_interval_seconds",
    "timeout_seconds", "max_image_bytes", "max_image_pixels", "detail",
  ]);
  const LOCAL_PRICE_DEFAULTS = {
    input_price_microusd_per_mtok: "0",
    output_price_microusd_per_mtok: "0",
    price_as_of: "not-applicable",
    price_source: "local-not-billed",
  };
  const CUSTOM_KINDS = {
    api: { label: "API 厂商", hint: "第三方 OpenAI 兼容接口：Key、模型与价格审计字段必填" },
    local: { label: "本地模型", hint: "本机 OpenAI 兼容服务（Ollama / LM Studio / vLLM）：免 Key、零计费" },
  };
  const ADD_PRESETS = {
    api: [
      { id: "openai", label: "OpenAI", key: "openai", base_url: "https://api.openai.com/v1" },
      { id: "moonshot", label: "Moonshot", key: "moonshot", base_url: "https://api.moonshot.cn/v1" },
      { id: "deepseekapi", label: "DeepSeek", key: "deepseekapi", base_url: "https://api.deepseek.com/v1" },
      { id: "openrouter", label: "OpenRouter", key: "openrouter", base_url: "https://openrouter.ai/api/v1" },
    ],
    local: [
      { id: "ollama", label: "Ollama", key: "ollama", base_url: "http://127.0.0.1:11434/v1" },
      { id: "lmstudio", label: "LM Studio", key: "lmstudio", base_url: "http://127.0.0.1:1234/v1" },
      { id: "vllm", label: "vLLM", key: "vllm", base_url: "http://127.0.0.1:8000/v1" },
    ],
  };
  const PRESET_KEYS = new Set(Object.values(ADD_PRESETS).flat().map(preset => preset.key));

  let addKind = "api";
  /* ZCode 模型供应商页的视图状态：当前选中的供应商、是否处于「添加供应商」
     面板、刷新中标记、每个供应商最近一次连接测试的内联结果。 */
  let selectedProvider = null;
  let addOpen = false;
  let refreshing = false;
  const testStates = {};

  /* 视觉模型不是对话模型：单独一块配置，不出现在模型菜单里。
     端点、模型、价格、图片上限都归操作员；运行时只读这份配置。 */
  const VISION_FIELDS = [
    ["base_url", "端点（OpenAI 兼容）", "https://api.moonshot.cn/v1"],
    ["model", "视觉模型", "moonshot-v1-8k-vision-preview"],
    ["api_key", "API Key", ""],
    ["input_price_microusd_per_mtok", "输入价 µUSD/MTok", ""],
    ["output_price_microusd_per_mtok", "输出价 µUSD/MTok", ""],
    ["price_as_of", "价格日期（YYYY-MM-DD / not-applicable）", ""],
    ["price_source", "价格来源", "operator-declared"],
    ["max_completion_tokens", "最大补全 tokens", "1024"],
    ["timeout_seconds", "超时（秒）", "120"],
    ["max_image_bytes", "图片上限（字节）", "10485760"],
    ["max_image_pixels", "像素上限", "4000000"],
    ["detail", "细节级别 low/high/auto", "high"],
    ["json_mode", "严格 JSON（1/0）", "1"],
  ];

  function fieldsForProvider(provider) {
    if (CHATCFG_FIELDS[provider]) return CHATCFG_FIELDS[provider];
    return [
      ["kind", "模型来源", "api"],
      ["label", "显示名称", provider], ["base_url", "Base URL", "http://127.0.0.1:8080/v1"],
      ["model", "模型", ""], ["api_key", "API Key（可选）", ""],
      ["input_price_microusd_per_mtok", "输入价 µUSD/MTok", "0"],
      ["output_price_microusd_per_mtok", "输出价 µUSD/MTok", "0"],
      ["price_as_of", "价格日期 / 不适用说明", "not-applicable"],
      ["price_source", "价格来源", "operator-declared"],
      ["min_interval_seconds", "最小间隔（秒）", "0"],
      ["max_completion_tokens", "最大补全 tokens", "2048"],
      ["max_context_tokens", "上下文窗口（tokens）", "200000"],
      ["max_output_tokens", "最大输出 tokens（0=默认）", "0"],
      ["supports_tools", "支持工具调用（1/0）", "1"],
      ["supports_parallel_tools", "支持并行工具（1/0）", "0"],
      ["supports_reasoning", "支持推理内容（1/0）", "0"],
      ["supports_effort", "支持思考强度（1/0）", "0"],
      ["reasoning_field", "推理字段名", "reasoning_content"],
      ["json_mode", "严格 JSON（1/0）", "1"],
      ["stream", "流式输出（1/0）", "1"],
      ["completion_field", "补全字段（max_tokens / max_completion_tokens）", "max_completion_tokens"],
      ["temperature_mode", "温度模式（send-configured / omit-unless-pinned / pin-zero）", "send-configured"],
    ];
  }

  function isCustomProvider(provider) {
    return !Object.hasOwn(CHATCFG_FIELDS, provider);
  }

  function kindLabel(kind) {
    return kind === "local" ? CUSTOM_KINDS.local.label : CUSTOM_KINDS.api.label;
  }

  function providerKind(provider, stored, entry) {
    if (provider === "local") return "local";
    if (!isCustomProvider(provider) || provider === "mock") return "api";
    const raw = String((stored && stored.kind) || (entry && entry.kind) || "api").trim().toLowerCase();
    return raw === "local" ? "local" : "api";
  }

  function setActive(el, on) {
    if (!el) return;
    if (el.classList) el.classList.toggle("active", on);
    if (typeof el.setAttribute === "function") el.setAttribute("aria-pressed", on ? "true" : "false");
  }

  function adoptDefaultChatModel(defaultKey) {
    adoptDefaultWorkModel(defaultKey);
    if (getChatModelTouched()) return;
    const models = getChatModels();
    /* 一个 composer、一个模型胶囊：工作区菜单里已经显式选过模型时，对话区跟随它，
       而不是回落到宿主 default_model。否则「我在工作区选了 DeepSeek，
       切到对话区发一条却走离线 mock」。显式设置全局默认走 setDefaultChatModel，
       不经过这里，所以那条路径仍然以用户刚设的默认值为准。 */
    const workChoice = typeof getWorkModelChoice === "function" ? getWorkModelChoice() : null;
    const inherited = workChoice && workChoice.touched
      ? models.find(m => m.key === workChoice.key && m.available)
      : null;
    const preferred = inherited || models.find(m => m.key === defaultKey && m.available);
    if (preferred && chatModelChoice.key !== preferred.key) {
      chatModelChoice.key = preferred.key;
      saveChatModelChoice();
      paintModelBadge();
      return;
    }
    if (models.some(m => m.key === chatModelChoice.key && m.available)) return;
    const entry = models.find(m => m.available);
    if (entry && chatModelChoice.key !== entry.key) {
      chatModelChoice.key = entry.key;
      saveChatModelChoice();
      paintModelBadge();
    }
  }

  async function loadChatModels() {
    const health = getHealth();
    if (!health || !health.live) return;
    try {
      const data = await fetch("/api/chat/models", { cache: "no-store" }).then(r => r.ok ? r.json() : null);
      if (data && Array.isArray(data.models)) {
        const catalogChanged = JSON.stringify(getChatModels()) !== JSON.stringify(data.models);
        const previousKey = chatModelChoice.key;
        setChatModels(data.models);
        adoptDefaultChatModel(data.default);
        if (chat.active) paintModelBadge();
        return catalogChanged || chatModelChoice.key !== previousKey;
      }
    } catch { /* 菜单打开时会重试 */ }
  }

  let chatModelEffortOpen = false;

  function chatEffortSupported() {
    return getChatModels().some(model =>
      model && model.key === chatModelChoice.key && model.available && model.supportsEffort);
  }

  function toggleChatModelEffort() {
    if (!chatEffortSupported()) return false;
    chatModelEffortOpen = !chatModelEffortOpen;
    renderChatModelMenu();
    return chatModelEffortOpen;
  }

  function pickChatModelEffort(level) {
    if (!CHAT_EFFORT_OPTIONS.includes(level) || !chatEffortSupported()) return;
    chatModelChoice.effort = level;
    chatModelEffortOpen = false;
    saveChatModelChoice();
    renderChatModelMenu();
    paintModelBadge();
  }

  function closeChatModelEffort() {
    chatModelEffortOpen = false;
  }

  function modelKindDescription(model) {
    if (model.kind !== "local") return model.label;
    const label = String(model.label || "").trim();
    return label && label !== CUSTOM_KINDS.local.label ? `本地模型 · ${label}` : "本地模型 · 本机推理";
  }

  function renderChatModelMenu() {
    const menu = document.getElementById("chat-model-menu");
    if (!menu) return;
    const rows = getChatModels().map(model => {
      const active = model.available && model.key === chatModelChoice.key;
      const title = model.key === "mock" ? "offline-mock" : (model.model || model.label);
      const description = !model.available ? model.reason
        : model.key === "mock" ? "离线演示与回归"
        : modelKindDescription(model);
      return `<button class="chat-model-option" type="button" data-chatmodel-pick="${esc(model.key)}" aria-pressed="${active}"${model.available ? "" : " disabled"}>
        <span class="chat-model-main">
          <span class="chat-model-title">${esc(title)}</span>
          <span class="chat-model-desc">${esc(description || "")}</span>
        </span>
        ${active ? '<span class="chat-model-current" aria-hidden="true">当前</span>' : ""}
      </button>`;
    }).join("");
    const effortOpen = chatModelEffortOpen && chatEffortSupported();
    const effort = chatModelChoice.effort === "high" ? "high" : "medium";
    const effortSection = chatEffortSupported() ? `
      <div class="chat-model-effort">
        <button class="chat-model-action" type="button" data-chatmodel-effort-toggle aria-expanded="${effortOpen}" aria-controls="chat-effort-options">
          <span>思考强度</span>
          <span class="chat-effort-value">${chatEffortLabel(effort)} <span class="chat-model-chevron" aria-hidden="true">⌄</span></span>
        </button>
        <div class="chat-effort-options" id="chat-effort-options" role="group" aria-label="思考强度"${effortOpen ? "" : " hidden"}>
          ${CHAT_EFFORT_OPTIONS.map(level => `<button class="chat-effort-option" type="button" data-chatmodel-effort-pick="${level}" aria-pressed="${effort === level}">${chatEffortLabel(level)}</button>`).join("")}
        </div>
      </div>` : "";
    menu.innerHTML = `<div class="chat-model-card">
      <div class="chat-model-list" role="group" aria-label="对话模型">${rows}</div>
      ${effortSection}
      <button class="chat-model-action chat-model-settings" type="button" data-chatmodel-settings><span>管理模型配置…</span><span aria-hidden="true">›</span></button>
    </div>`;
  }

  async function syncChatConfig() {
    const health = getHealth();
    if (!health || !health.live) return;
    try {
      const data = await fetch("/api/settings/model-config", { cache: "no-store" }).then(r => r.ok ? r.json() : null);
      if (!data) return;
      setChatConfig(data.config || { providers: {}, default_model: "mock" });
      setChatConfigSource(data.source || null);
      if (Array.isArray(data.models)) setChatModels(data.models);
      renderChatConfig(true);
    } catch { /* 设置页会显示加载失败 */ }
  }

  function providerMark(key, label) {
    if (key === "kimi") return "K";
    if (key === "deepseek") return "D";
    if (key === "local") return "L";
    if (key === "vision") return "V";
    if (key === "mock") return "M";
    const text = String(label || key || "").trim();
    return (text[0] || "?").toUpperCase();
  }

  /* 与 ZCode 供应商导航一致的状态摘要：可用显示模型名，未配置给出缺项数。 */
  function providerStatus(provider, entry) {
    if (provider === "vision") {
      const vision = (getChatConfig() && getChatConfig().vision) || {};
      const ready = !!(vision.base_url && vision.model && vision.price_as_of);
      return ready
        ? { ok: true, text: `已配置 · ${vision.model}`, title: "" }
        : { ok: false, text: "未配置 · 视觉工具不会注册", title: "未配置 · 视觉工具不会注册" };
    }
    if (entry && entry.available) return { ok: true, text: `可用 · ${entry.model || provider}`, title: "" };
    const reason = entry ? entry.reason : "未配置";
    const missing = reason.includes("缺少") ? (reason.split("缺少")[1].match(/、/g) || []).length + 1 : 1;
    return { ok: false, text: `未配置 · 缺 ${missing} 项`, title: reason };
  }

  function renderChatConfig(preserveInputs = false) {
    const defaultSlot = document.getElementById("chatcfg-default");
    const cardsSlot = document.getElementById("chatcfg-cards");
    const navSlot = document.getElementById("chatcfg-nav");
    if (!defaultSlot || !cardsSlot) return;
    const before = {};
    if (preserveInputs) {
      document.querySelectorAll("#chatcfg input").forEach(input => {
        if (input.type !== "password") before[input.id] = input.value;
      });
    }
    const chatConfig = getChatConfig(), chatModels = getChatModels(), chatConfigSource = getChatConfigSource();
    const providers = (chatConfig && chatConfig.providers) || {};
    const builtinLabels = { kimi: "Kimi 云端", deepseek: "DeepSeek 云端", local: "本地模型", mock: "离线 Mock" };
    const providerLabel = key => {
      const dynamic = String((chatModels.find(m => m.key === key) || {}).label || "")
        || String(providers[key]?.label || "");
      /* 本地模型允许操作员改名：目录/设置里的显示名称优先于内置默认字面量。 */
      if (key === "local") return dynamic || "本地模型";
      return builtinLabels[key] || dynamic || key;
    };
    const currentDefault = (chatConfig && chatConfig.default_model) || "mock";
    const customKeys = Object.keys(providers).filter(isCustomProvider);
    const knownProviders = [...Object.keys(CHATCFG_FIELDS), ...customKeys, "vision"];
    /* 初始选中：全局默认所属供应商，否则第一项内置供应商（离线 mock 不是可编辑端点）。 */
    if (!addOpen && (!selectedProvider || !knownProviders.includes(selectedProvider))) {
      selectedProvider = knownProviders.includes(currentDefault) ? currentDefault : "kimi";
      if (!knownProviders.includes(selectedProvider)) selectedProvider = knownProviders[0];
    }
    // 全局默认从共享目录动态生成：mock 永远可选，其余按目录可用性；
    // 新增/删除自定义端点后目录会随之变化，这里不再维护静态名单。
    const defaultKeys = ["mock", ...chatModels.filter(m => m.key !== "mock").map(m => m.key)];
    defaultSlot.innerHTML = `<span class="chatcfg-label">全局默认模型</span>` + defaultKeys.map(key => {
      const entry = chatModels.find(m => m.key === key);
      const usable = key === "mock" || (entry && entry.available);
      return `<button type="button" class="chatcfg-radio${currentDefault === key ? " active" : ""}" data-chatcfg-default="${esc(key)}"${usable ? "" : " disabled"} title="${usable ? "" : esc(entry ? entry.reason : "未配置")}"><span class="dot${usable ? " ok" : ""}"></span>${esc(providerLabel(key))}</button>`;
    }).join("");
    const sourceLine = (() => {
      if (!chatConfigSource || !chatConfigSource.path) return "";
      const fmt = seconds => seconds ? new Date(seconds * 1000).toLocaleString() : "—";
      const stale = chatConfigSource.stale ? `<b class="bad">配置文件比本进程新（本进程加载于 ${esc(fmt(chatConfigSource.loadedAt))}）——重启后生效</b>` : `<span class="dim">本进程已加载最新配置</span>`;
      return `<p class="chatcfg-source">配置文件：<code>${esc(chatConfigSource.path)}</code> · 最后修改 ${esc(fmt(chatConfigSource.fileMtime))} · ${stale}</p>`;
    })();
    const scopeNote = (provider, kind) => {
      if (provider === "local") return "本地模型端点：免 Key、零计费（local-not-billed）；可在设置页修改；与对话、委托运行共用。";
      if (isCustomProvider(provider)) {
        return kind === "local"
          ? "自定义本地模型：OpenAI 兼容本机服务，免 Key、零计费（local-not-billed）；与对话、委托运行共用。"
          : "自定义 API 厂商：OpenAI 兼容端点，操作员显式信任边界；与对话、委托运行共用。";
      }
      return "同时用于对话与委托运行（设置 &gt; 环境 &gt; 默认）。云端端点固定为官方地址，不能在这里改。";
    };
    const kindFieldHtml = (provider, current) => `<div class="chatcfg-field chatcfg-field-kind"><span>模型来源</span><span class="chatcfg-kind" role="group" aria-label="模型来源"><button type="button" class="chatcfg-kind-btn${current === "api" ? " active" : ""}" id="chatcfg-${esc(provider)}-kind-btn-api" data-chatcfg-card-kind="api" data-chatcfg-card-provider="${esc(provider)}" aria-pressed="${current === "api"}">${esc(CUSTOM_KINDS.api.label)}</button><button type="button" class="chatcfg-kind-btn${current === "local" ? " active" : ""}" id="chatcfg-${esc(provider)}-kind-btn-local" data-chatcfg-card-kind="local" data-chatcfg-card-provider="${esc(provider)}" aria-pressed="${current === "local"}">${esc(CUSTOM_KINDS.local.label)}</button></span><input id="chatcfg-${esc(provider)}-kind" type="hidden" value="${current}"></div>`;
    const fieldHtmlFor = (provider, stored, cardKind) => ([name, label, placeholder]) => {
      if (name === "kind") return kindFieldHtml(provider, cardKind);
      const value = name === "api_key" ? "" : String(stored[name] ?? "");
      const hint = name === "api_key" ? (stored.api_key_set ? `已保存 ${esc(stored.api_key_masked || "")} · 留空保持不变` : "未设置") : "";
      const hidden = cardKind === "local" && PRICE_FIELD_NAMES.has(name) ? " hidden" : "";
      return `<label class="chatcfg-field" id="chatcfg-${esc(provider)}-row-${esc(name)}"${hidden}><span>${esc(label)}${hint ? `<i>${hint}</i>` : ""}</span><input id="chatcfg-${provider}-${name}" type="${name === "api_key" ? "password" : "text"}" value="${esc(value)}" placeholder="${esc(placeholder)}" autocomplete="off" spellcheck="false"></label>`;
    };
    const testStateHtml = provider => {
      const state = testStates[provider];
      return `<span class="chatcfg-test-result${state ? ` ${state.status}` : ""}" data-chatcfg-test-state="${esc(provider)}" role="status" aria-live="polite">${state ? esc(state.message) : ""}</span>`;
    };
    const cardHtml = (provider, fields) => {
      const stored = providers[provider] || {};
      const entry = chatModels.find(m => m.key === provider);
      const cardKind = providerKind(provider, stored, entry);
      const status = providerStatus(provider, entry);
      const statusHtml = status.ok
        ? `<span class="chatcfg-status ok"${status.title ? ` title="${esc(status.title)}"` : ""}>${esc(status.text)}</span>`
        : `<span class="chatcfg-status bad" title="${esc(status.title)}">${esc(status.text)}</span>`;
      const fieldHtml = fieldHtmlFor(provider, stored, cardKind);
      const connectionFields = fields.filter(([name]) => CONNECTION_FIELD_NAMES.has(name));
      const priceFields = fields.filter(([name]) => PRICE_FIELD_NAMES.has(name));
      const advancedFields = fields.filter(([name]) => ADVANCED_FIELD_NAMES.has(name));
      const capabilityFields = fields.filter(([name]) => CAPABILITY_FIELD_NAMES.has(name) && !ADVANCED_FIELD_NAMES.has(name));
      const groupHtml = (title, list, attrs = "") => list.length
        ? `<div class="chatcfg-group"${attrs}><div class="chatcfg-group-title">${esc(title)}</div><div class="chatcfg-grid">${list.map(fieldHtml).join("")}</div></div>`
        : "";
      const priceGroup = groupHtml("计费与审计", priceFields, ` id="chatcfg-${esc(provider)}-price-group"${cardKind === "local" ? " hidden" : ""}`);
      const capabilityTitle = isCustomProvider(provider) || provider === "local" ? "模型能力" : "请求选项";
      const advanced = advancedFields.length
        ? `<details class="chatcfg-advanced"><summary>高级请求选项</summary><div class="chatcfg-grid">${advancedFields.map(fieldHtml).join("")}</div></details>`
        : "";
      const title = providerLabel(provider);
      const actions = `<button type="button" class="chat-act strong" data-chatcfg-save="${esc(provider)}">保存</button>`
        + `<button type="button" class="chat-act" data-chatcfg-test="${esc(provider)}">测试连接</button>`
        + `${stored.api_key_set ? `<button type="button" class="chat-act" data-chatcfg-clearkey="${esc(provider)}">清除密钥</button>` : ""}`
        + `${isCustomProvider(provider) ? `<button type="button" class="chat-act" data-chatcfg-delete="${esc(provider)}">删除端点</button>` : ""}`;
      const badge = isCustomProvider(provider)
        ? `<span class="chatcfg-kind-badge ${cardKind}" id="chatcfg-${esc(provider)}-kind-badge" data-chatcfg-kind-badge="${cardKind}">${esc(kindLabel(cardKind))}</span>`
        : "";
      const hidden = addOpen || selectedProvider !== provider ? " hidden" : "";
      return `<div class="chatcfg-card" data-chatcfg-card="${esc(provider)}"${hidden}>`
        + `<div class="chatcfg-card-head"><span class="chatcfg-mark ${cardKind}" aria-hidden="true">${esc(providerMark(provider, title))}</span><b>${esc(title)}</b>${isCustomProvider(provider) ? `<code class="chatcfg-key">${esc(provider)}</code>` : ""}${badge}${statusHtml}</div>`
        + `<p class="chatcfg-scope">${scopeNote(provider, cardKind)}</p>`
        + groupHtml("连接", connectionFields)
        + priceGroup
        + groupHtml(capabilityTitle, capabilityFields)
        + advanced
        + `<div class="chatcfg-actions">${actions}${testStateHtml(provider)}<span class="chatcfg-note">留空保存 = 清除该项（回落到环境变量/默认）</span></div></div>`;
    };
    const vision = (chatConfig && chatConfig.vision) || {};
    const visionReady = !!(vision.base_url && vision.model && vision.price_as_of);
    const visionStatus = visionReady
      ? `<span class="chatcfg-status ok">已配置 · ${esc(vision.model)}</span>`
      : `<span class="chatcfg-status bad">未配置 · 视觉工具不会注册</span>`;
    const visionFieldHtml = ([name, label, placeholder]) => {
      const value = name === "api_key" ? "" : String(vision[name] ?? "");
      const hint = name === "api_key"
        ? (vision.api_key_set ? `已保存 ${esc(vision.api_key_masked || "")} · 留空保持不变` : "未设置（本地端点可留空）")
        : "";
      return `<label class="chatcfg-field" id="chatcfg-vision-row-${esc(name)}"><span>${esc(label)}${hint ? `<i>${hint}</i>` : ""}</span><input id="chatcfg-vision-${esc(name)}" type="${name === "api_key" ? "password" : "text"}" value="${esc(value)}" placeholder="${esc(placeholder)}" autocomplete="off" spellcheck="false"></label>`;
    };
    const visionGroup = (title, list) => list.length
      ? `<div class="chatcfg-group"><div class="chatcfg-group-title">${title}</div><div class="chatcfg-grid">${list.map(visionFieldHtml).join("")}</div></div>`
      : "";
    const visionActions = `<button type="button" class="chat-act strong" data-chatcfg-save="vision">保存</button>`
      + `<button type="button" class="chat-act" data-chatcfg-test="vision">测试连接</button>`
      + `${vision.api_key_set ? `<button type="button" class="chat-act" data-chatcfg-clearkey="vision">清除密钥</button>` : ""}`
      + `${visionReady ? `<button type="button" class="chat-act" data-chatcfg-vision-delete>删除配置</button>` : ""}`;
    const visionHidden = addOpen || selectedProvider !== "vision" ? " hidden" : "";
    const visionCard = `<div class="chatcfg-card" data-chatcfg-card="vision"${visionHidden}>`
      + `<div class="chatcfg-card-head"><span class="chatcfg-mark vision" aria-hidden="true">V</span><b>视觉模型</b>${visionStatus}</div>`
      + `<p class="chatcfg-scope">vision_inspect 的独立后端：截图只在这个开关打开时发送到该端点；价格必填，按调用计入 run 预算。</p>`
      + visionGroup("连接", VISION_FIELDS.filter(([name]) => CONNECTION_FIELD_NAMES.has(name)))
      + visionGroup("计费与审计", VISION_FIELDS.filter(([name]) => PRICE_FIELD_NAMES.has(name)))
      + visionGroup("模型能力", VISION_FIELDS.filter(([name]) => CAPABILITY_FIELD_NAMES.has(name)))
      + `<div class="chatcfg-actions">${visionActions}${testStateHtml("vision")}<span class="chatcfg-note">留空保存 = 清除该项；测试连接会发送一张 64×64 测试图</span></div></div>`;
    const addFieldHtml = ([name, label, placeholder], localKind) => {
      const hidden = localKind && PRICE_FIELD_NAMES.has(name) ? " hidden" : "";
      return `<label class="chatcfg-field" id="chatcfg-add-row-${esc(name)}"${hidden}><span>${esc(label)}</span><input id="chatcfg-add-${esc(name)}" type="${name === "api_key" ? "password" : "text"}" value="${esc(ADD_DEFAULTS[name])}" placeholder="${esc(placeholder)}" autocomplete="off" spellcheck="false"></label>`;
    };
    const presetRow = kind => `<div class="chatcfg-presets" id="chatcfg-add-presets-${kind}"${addKind === kind ? "" : " hidden"}><span class="chatcfg-preset-label">快捷预设</span>${ADD_PRESETS[kind].map(preset => `<button type="button" class="chatcfg-preset" data-chatcfg-preset="${esc(preset.id)}">${esc(preset.label)}</button>`).join("")}</div>`;
    const addConnectionFields = ADD_FIELDS.filter(([name]) => CONNECTION_FIELD_NAMES.has(name));
    const addPriceFields = ADD_FIELDS.filter(([name]) => PRICE_FIELD_NAMES.has(name));
    const addOptionFields = ADD_FIELDS.filter(([name]) => !CONNECTION_FIELD_NAMES.has(name) && !PRICE_FIELD_NAMES.has(name));
    const addHidden = addOpen ? "" : " hidden";
    const addCard = `<div class="chatcfg-card chatcfg-add" data-chatcfg-add-card${addHidden}>`
      + `<div class="chatcfg-card-head"><span class="chatcfg-mark api" aria-hidden="true">+</span><b>添加模型供应商</b></div>`
      + `<p class="chatcfg-scope">API 厂商或本地模型都走 OpenAI 兼容协议：操作员显式信任边界；保存到本机 chat-config.json，与对话、委托运行共用。</p>`
      + `<div class="chatcfg-add-kind-row"><span class="chatcfg-kind" role="group" aria-label="模型来源"><button type="button" class="chatcfg-kind-btn${addKind === "api" ? " active" : ""}" id="chatcfg-add-kind-api" data-chatcfg-add-kind="api" aria-pressed="${addKind === "api"}">${esc(CUSTOM_KINDS.api.label)}</button><button type="button" class="chatcfg-kind-btn${addKind === "local" ? " active" : ""}" id="chatcfg-add-kind-local" data-chatcfg-add-kind="local" aria-pressed="${addKind === "local"}">${esc(CUSTOM_KINDS.local.label)}</button></span><span class="chatcfg-kind-hint" id="chatcfg-add-kind-hint">${esc(CUSTOM_KINDS[addKind].hint)}</span></div>`
      + presetRow("api") + presetRow("local")
      + `<div class="chatcfg-group"><div class="chatcfg-group-title">连接</div><div class="chatcfg-grid">${addConnectionFields.map(field => addFieldHtml(field, addKind === "local")).join("")}</div></div>`
      + `<div class="chatcfg-group" id="chatcfg-add-price-group"${addKind === "local" ? " hidden" : ""}><div class="chatcfg-group-title">计费与审计</div><div class="chatcfg-grid">${addPriceFields.map(field => addFieldHtml(field, addKind === "local")).join("")}</div></div>`
      + `<details class="chatcfg-advanced"><summary>高级请求选项</summary><div class="chatcfg-grid">${addOptionFields.map(field => addFieldHtml(field, addKind === "local")).join("")}</div></details>`
      + `<div class="chatcfg-actions"><button type="button" class="chat-act strong" data-chatcfg-add>添加端点</button><button type="button" class="chat-act" data-chatcfg-add-cancel>取消</button><span class="chatcfg-note">Key、Base URL、模型必填；API 厂商需价格审计字段，本地模型自动记 0 / not-applicable / local-not-billed</span></div></div>`;
    const navItem = (key, label, kind, status) => {
      const active = !addOpen && selectedProvider === key;
      return `<button type="button" class="chatcfg-nav-item${active ? " is-active" : ""}" data-chatcfg-select="${esc(key)}" aria-current="${active ? "true" : "false"}" title="${esc(label)}"><span class="chatcfg-nav-mark ${kind}" aria-hidden="true">${esc(providerMark(key, label))}</span><span class="chatcfg-nav-text"><b>${esc(label)}</b><small>${esc(status.text)}</small></span><span class="chatcfg-nav-dot ${status.ok ? "ok" : "bad"}" aria-hidden="true"></span></button>`;
    };
    const builtinNav = Object.keys(CHATCFG_FIELDS).map(key => navItem(
      key, providerLabel(key), providerKind(key, providers[key] || {}, chatModels.find(m => m.key === key)),
      providerStatus(key, chatModels.find(m => m.key === key)),
    )).join("");
    const customNav = customKeys.length
      ? customKeys.map(key => navItem(
        key, providerLabel(key), providerKind(key, providers[key] || {}, chatModels.find(m => m.key === key)),
        providerStatus(key, chatModels.find(m => m.key === key)),
      )).join("")
      : `<div class="chatcfg-nav-empty">还没有自定义供应商</div>`;
    if (navSlot) {
      navSlot.innerHTML = `<div class="chatcfg-nav-group"><div class="chatcfg-nav-label">内置供应商</div>${builtinNav}</div>`
        + `<div class="chatcfg-nav-group"><div class="chatcfg-nav-label">自定义供应商</div>${customNav}</div>`
        + `<div class="chatcfg-nav-group"><div class="chatcfg-nav-label">工具模型</div>${navItem("vision", "视觉模型", "vision", providerStatus("vision", null))}</div>`;
    }
    cardsSlot.innerHTML = sourceLine
      + visionCard
      + Object.entries(CHATCFG_FIELDS).map(([provider, fields]) => cardHtml(provider, fields)).join("")
      + customKeys.map(provider => cardHtml(provider, fieldsForProvider(provider))).join("")
      + addCard;
    if (preserveInputs) {
      for (const [id, value] of Object.entries(before)) {
        const input = document.getElementById(id);
        if (!input) continue;
        input.value = value;
        /* 未保存的来源切换也要保住：卡片重绘按已保存配置生成，这里按记忆的
           kind 重新同步按钮、徽章与价格行，避免界面和表单值各说各话。 */
        if (id.startsWith("chatcfg-") && id.endsWith("-kind")) {
          setCardChatKind(id.slice("chatcfg-".length, -"-kind".length), value);
        }
      }
    }
  }

  async function postConfig(body) {
    const response = await fetch("/api/settings/model-config", {
      method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body),
    });
    const data = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(data.error || `HTTP ${response.status}`);
    setChatConfig(data.config);
    setChatConfigSource(data.source || getChatConfigSource());
    if (Array.isArray(data.models)) setChatModels(data.models);
    return data;
  }

  function collectConfigValues(provider, fields) {
    const values = {};
    for (const [name] of fields) {
      const input = document.getElementById(`chatcfg-${provider}-${name}`);
      if (!input) continue;
      const value = String(input.value || "").trim();
      if (name === "api_key" && !value) continue;
      values[name] = value;
    }
    /* 本地模型零计费是事实而非报价：保存时统一写 0 与 local-not-billed，
       避免切换来源后残留上一份价格把本地端点算成付费模型。 */
    if (provider !== "mock" && provider !== "vision" && isCustomProvider(provider)
        && String(values.kind || "").trim().toLowerCase() === "local") {
      Object.assign(values, LOCAL_PRICE_DEFAULTS);
    }
    return values;
  }

  async function saveChatConfig(provider) {
    const fields = provider === "vision"
      ? VISION_FIELDS
      : (CHATCFG_FIELDS[provider] || (isCustomProvider(provider) && provider !== "mock" ? fieldsForProvider(provider) : null));
    if (!provider || !fields) return;
    const values = collectConfigValues(provider, fields);
    try {
      await postConfig({ provider, values });
      renderChatConfig(true);
      paintModelBadge();
      toast("已保存（本机）");
    } catch (error) { toast("保存失败：" + error.message); }
  }

  /* 新增自定义模型：Key 是环境变量前缀，后端校验 ASCII 字母数字且不与
     内置重名；base_url/model 缺一不可。API 厂商携带表单里的价格审计
     字段；本地模型自动写 0 + not-applicable + local-not-billed。
     成功后清空表单（renderChatConfig(true) 会先还原输入，清空必须在其后）。 */
  async function addChatConfigProvider() {
    const values = {};
    let key = "";
    for (const [name] of ADD_FIELDS) {
      const input = document.getElementById(`chatcfg-add-${name}`);
      if (!input) continue;
      const value = String(input.value || "").trim();
      if (name === "key") { key = value.toLowerCase(); continue; }
      if (name === "api_key" && !value) continue;
      values[name] = value;
    }
    values.kind = addKind;
    if (addKind === "local") Object.assign(values, LOCAL_PRICE_DEFAULTS);
    if (!/^[a-z0-9]+$/.test(key) || RESERVED_PROVIDER_KEYS.includes(key)) {
      toast("端点 Key 只能是 ASCII 字母数字，且不能与内置端点重名");
      return;
    }
    if (!values.base_url || !values.model) {
      toast("Base URL 与模型必填");
      return;
    }
    try {
      const data = await postConfig({ provider: key, values });
      /* 添加成功后关闭添加面板并选中新供应商（ZCode：创建后直接进入该供应商详情）。 */
      addOpen = false;
      selectedProvider = key;
      renderChatConfig(true);
      if (data.default) adoptDefaultChatModel(data.default);
      paintModelBadge();
      for (const [name] of ADD_FIELDS) {
        const input = document.getElementById(`chatcfg-add-${name}`);
        if (input) input.value = ADD_DEFAULTS[name];
      }
      setAddChatKind("api");
      toast(`已添加自定义端点 ${key}`);
    } catch (error) { toast("添加失败：" + error.message); }
  }

  /* 添加表单的来源切换：本地模型隐藏并锁定价格审计字段，
     API 厂商恢复表单默认值；切换不重绘 DOM，已填的 Key/模型不会丢。 */
  function setAddChatKind(kind) {
    const next = kind === "local" ? "local" : "api";
    const previous = addKind;
    addKind = next;
    for (const option of ["api", "local"]) {
      setActive(document.getElementById(`chatcfg-add-kind-${option}`), option === next);
      const presets = document.getElementById(`chatcfg-add-presets-${option}`);
      if (presets) presets.hidden = option !== next;
    }
    const hint = document.getElementById("chatcfg-add-kind-hint");
    if (hint) hint.textContent = CUSTOM_KINDS[next].hint;
    const addPriceGroup = document.getElementById("chatcfg-add-price-group");
    if (addPriceGroup) addPriceGroup.hidden = next === "local";
    for (const name of PRICE_FIELD_NAMES) {
      const row = document.getElementById(`chatcfg-add-row-${name}`);
      if (row) row.hidden = next === "local";
      const input = document.getElementById(`chatcfg-add-${name}`);
      if (!input) continue;
      if (next === "local") input.value = LOCAL_PRICE_DEFAULTS[name];
      else if (previous === "local") input.value = ADD_DEFAULTS[name];
    }
    const baseUrl = document.getElementById("chatcfg-add-base_url");
    if (baseUrl) baseUrl.placeholder = next === "local" ? "http://127.0.0.1:11434/v1" : "https://api.example.com/v1";
    const apiKey = document.getElementById("chatcfg-add-api_key");
    if (apiKey) apiKey.placeholder = next === "local" ? "本地服务通常免鉴权，可留空" : "sk-...";
  }

  /* 快捷预设只填来源相关的默认值（Key/显示名称/Base URL），模型名与
     Key 仍由操作员按自己账号或本机实际拉取的模型填写。 */
  function applyChatPreset(id) {
    let found = null;
    for (const [kind, presets] of Object.entries(ADD_PRESETS)) {
      const preset = presets.find(item => item.id === id);
      if (preset) { found = { ...preset, kind }; break; }
    }
    if (!found) return;
    setAddChatKind(found.kind);
    const fill = (name, value) => {
      if (value === undefined || value === null) return;
      const input = document.getElementById(`chatcfg-add-${name}`);
      if (input) input.value = value;
    };
    fill("base_url", found.base_url);
    fill("label", found.label);
    const keyInput = document.getElementById("chatcfg-add-key");
    if (keyInput && (!keyInput.value || keyInput.value === ADD_DEFAULTS.key || PRESET_KEYS.has(keyInput.value))) {
      keyInput.value = found.key;
    }
    const modelInput = document.getElementById("chatcfg-add-model");
    if (modelInput && !modelInput.value) modelInput.value = found.model || "";
    toast(`已套用预设 ${found.label}`);
  }

  /* 已保存的自定义模型卡片上切换来源：更新隐藏 kind 输入与徽章，
     本地模型隐藏价格字段并写成零计费默认值。保存后才落盘。 */
  function setCardChatKind(provider, kind) {
    if (!isCustomProvider(provider) || provider === "mock" || provider === "vision") return;
    const next = kind === "local" ? "local" : "api";
    const input = document.getElementById(`chatcfg-${provider}-kind`);
    if (input) input.value = next;
    for (const option of ["api", "local"]) {
      setActive(document.getElementById(`chatcfg-${provider}-kind-btn-${option}`), option === next);
    }
    const priceGroup = document.getElementById(`chatcfg-${provider}-price-group`);
    if (priceGroup) priceGroup.hidden = next === "local";
    for (const name of PRICE_FIELD_NAMES) {
      const row = document.getElementById(`chatcfg-${provider}-row-${name}`);
      if (row) row.hidden = next === "local";
      if (next === "local") {
        const priceInput = document.getElementById(`chatcfg-${provider}-${name}`);
        if (priceInput) priceInput.value = LOCAL_PRICE_DEFAULTS[name];
      } else if (name === "price_source") {
        const priceInput = document.getElementById(`chatcfg-${provider}-${name}`);
        if (priceInput && priceInput.value === "local-not-billed") priceInput.value = "operator-declared";
      }
    }
    const badge = document.getElementById(`chatcfg-${provider}-kind-badge`);
    if (badge) {
      badge.textContent = kindLabel(next);
      if (badge.classList) {
        badge.classList.toggle("api", next === "api");
        badge.classList.toggle("local", next === "local");
      }
      if (typeof badge.setAttribute === "function") badge.setAttribute("data-chatcfg-kind-badge", next);
    }
  }

  /* 删除自定义端点。后端在删除的是全局默认时回落 mock；这里用返回的
     default 同步 Chat 选择与 Work 徽章，避免界面继续显示已删除的端点。 */
  async function deleteChatConfigProvider(provider) {
    if (!isCustomProvider(provider)) return;
    const wasDefault = (getChatConfig() || {}).default_model === provider;
    try {
      const data = await postConfig({ provider, delete_provider: true });
      if (selectedProvider === provider) selectedProvider = null;
      delete testStates[provider];
      renderChatConfig(true);
      if (data.default) adoptDefaultChatModel(data.default);
      paintModelBadge();
      toast(`已删除自定义端点 ${provider}${wasDefault ? " · 全局默认回落 mock" : ""}`);
    } catch (error) { toast("删除失败：" + error.message); }
  }

  async function clearChatConfigKey(provider) {
    try {
      await postConfig({ provider, values: { api_key: "" } });
      renderChatConfig(true);
      paintModelBadge();
      toast("密钥已清除（回落到环境变量）");
    } catch (error) { toast("清除失败：" + error.message); }
  }

  async function setDefaultChatModel(key) {
    try {
      await postConfig({ default_model: key });
      adoptDefaultWorkModel?.(key);
      if (!getChatModelTouched()) {
        const entry = getChatModels().find(m => m.key === key && m.available);
        /* 显式改全局默认 = 一次明确选择：标记 touched，避免后续刷新时被
           「工作区已选模型」的继承规则悄悄改回。 */
        if (entry) { chatModelChoice.key = key; saveChatModelChoice(true); }
      }
      renderChatConfig(true);
      paintModelBadge();
      toast(`全局默认模型：${key}`);
    } catch (error) { toast("设置失败：" + error.message); }
  }

  async function testChatConfig(provider = "vision") {
    /* ZCode：测试状态就地显示在供应商详情里（正在测试 / 连接成功 / 连接失败：原因），
       toast 仍保留给跨面板反馈。先收集表单值再重绘，避免密码框清空未保存的密钥。 */
    const fields = provider === "vision"
      ? VISION_FIELDS
      : (CHATCFG_FIELDS[provider] || (isCustomProvider(provider) && provider !== "mock" ? fieldsForProvider(provider) : null));
    const values = fields ? collectConfigValues(provider, fields) : null;
    testStates[provider] = { status: "testing", message: "正在测试连接…" };
    renderChatConfig(true);
    try {
      if (values) {
        /* 连接测试读的是已保存配置：先落盘当前卡片值，再测，测的就是眼前这份。 */
        await postConfig({ provider, values });
      }
      const response = await fetch("/api/settings/model-config/test", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ provider }),
      });
      const data = await response.json().catch(() => ({}));
      if (!response.ok || !data.ok) {
        const reason = data.message || data.error || `HTTP ${response.status}`;
        testStates[provider] = { status: "fail", message: `连接失败：${reason}` };
        renderChatConfig(true);
        toast(`测试失败：${reason}`);
        return false;
      }
      const reply = data.answer || data.reply;
      const answer = reply ? ` · 回答 ${reply}` : "";
      const latency = data.latency_ms ? ` · ${num(data.latency_ms)} ms` : "";
      testStates[provider] = { status: "ok", message: `连接成功 · ${data.model || provider}${latency}` };
      toast(`连接成功 · ${data.model || provider}${latency}${answer}`);
      renderChatConfig(true);
      return true;
    } catch (error) {
      testStates[provider] = { status: "fail", message: `连接失败：${error.message}` };
      renderChatConfig(true);
      toast("测试失败：" + error.message);
      return false;
    }
  }

  /* ---- ZCode 模型供应商页的视图切换：选中供应商 / 打开或关闭添加面板 / 刷新目录 ---- */
  function selectChatConfigProvider(provider) {
    if (!provider) return;
    addOpen = false;
    selectedProvider = provider;
    renderChatConfig(true);
  }

  function openAddChatConfig() {
    addOpen = true;
    renderChatConfig(true);
  }

  function closeAddChatConfig() {
    if (!addOpen) return;
    addOpen = false;
    renderChatConfig(true);
  }

  async function refreshChatConfig() {
    if (refreshing) return;
    refreshing = true;
    const button = document.getElementById("chatcfg-refresh");
    if (button) {
      button.classList.add("is-loading");
      button.setAttribute("aria-busy", "true");
    }
    try {
      await syncChatConfig();
      toast("模型目录已刷新");
    } finally {
      refreshing = false;
      const current = document.getElementById("chatcfg-refresh");
      if (current) {
        current.classList.remove("is-loading");
        current.removeAttribute("aria-busy");
      }
    }
  }

  async function deleteVisionConfig() {
    try {
      await postConfig({ provider: "vision", delete_provider: true });
      if (selectedProvider === "vision") selectedProvider = null;
      delete testStates.vision;
      renderChatConfig(true);
      toast("视觉模型配置已删除");
    } catch (error) { toast("删除失败：" + error.message); }
  }

  return {
    adoptDefaultChatModel, loadChatModels, renderChatModelMenu, syncChatConfig,
    renderChatConfig, saveChatConfig, clearChatConfigKey, setDefaultChatModel,
    addChatConfigProvider, deleteChatConfigProvider,
    setAddChatKind, applyChatPreset, setCardChatKind,
    testChatConfig, deleteVisionConfig,
    selectChatConfigProvider, openAddChatConfig, closeAddChatConfig, refreshChatConfig,
    toggleChatModelEffort, pickChatModelEffort, closeChatModelEffort,
  };
}
