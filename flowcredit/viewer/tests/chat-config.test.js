import test from "node:test";
import assert from "node:assert/strict";

import { esc } from "../core/format.js";
import { createChatConfig } from "../app/chat-config.js";

/* 设置页 = 全局模型目录：一份目录、一处默认值，自定义端点可增删。
   这里用假 DOM 断言渲染合同，用假 fetch 断言 POST 合同。 */

const SNAPSHOT = {
  config: { version: "fcode.chat-config/v1", providers: {}, default_model: "mock" },
  models: [{ key: "mock", available: true, label: "offline-mock", model: "mock" }],
  default: "mock",
  source: null,
};

function harness({ chatTouched = false, models, chatConfig = null, workChoice = null } = {}) {
  const chatChoice = { key: "mock" };
  const work = [];
  const toasts = [];
  const posts = [];
  const els = {};
  const state = {
    models: models || [
      { key: "mock", available: true, label: "offline-mock", model: "mock" },
      { key: "kimi", available: true, label: "Kimi 云端", model: "kimi-k3.1-pro", supportsEffort: true },
    ],
    config: chatConfig,
  };
  let fetchImpl = null;
  globalThis.document = {
    getElementById: id => (els[id] ||= { id, innerHTML: "", value: "", dataset: {}, textContent: "", isConnected: true, type: "text" }),
    querySelectorAll: () => [],
    createElement: () => ({ id: "", innerHTML: "", value: "", dataset: {}, textContent: "" }),
  };
  globalThis.fetch = async (url, init) => {
    const call = { url: String(url), body: init ? JSON.parse(init.body) : null };
    posts.push(call);
    if (!fetchImpl) throw new Error(`unexpected fetch ${url}`);
    return fetchImpl(call);
  };
  const config = createChatConfig({
    esc, num: String,
    chat: { active: false },
    chatModelChoice: chatChoice,
    saveChatModelChoice() {},
    paintModelBadge() {},
    toast: msg => toasts.push(msg),
    adoptDefaultWorkModel: key => work.push(key),
    getHealth: () => ({ live: true }),
    getChatModels: () => state.models,
    setChatModels() {},
    getChatConfig: () => state.config,
    setChatConfig: value => { state.config = value; },
    getChatConfigSource: () => null,
    setChatConfigSource() {},
    getChatModelTouched: () => chatTouched,
    getWorkModelChoice: () => workChoice,
  });
  return { config, chatChoice, work, toasts, posts, els, setFetch: fn => { fetchImpl = fn; }, state };
}

test("the shared default synchronizes chat and work", () => {
  const { config, chatChoice, work } = harness();
  config.adoptDefaultChatModel("kimi");
  assert.equal(chatChoice.key, "kimi");
  assert.deepEqual(work, ["kimi"]);
});

test("an explicit chat choice is preserved while work adopts the shared default", () => {
  const { config, chatChoice, work } = harness({ chatTouched: true });
  config.adoptDefaultChatModel("kimi");
  assert.equal(chatChoice.key, "mock");
  assert.deepEqual(work, ["kimi"]);
});

test("an untouched chat inherits the model already picked in work", () => {
  const { config, chatChoice } = harness({
    models: [
      { key: "mock", available: true, label: "offline-mock", model: "mock" },
      { key: "deepseek", available: true, label: "DeepSeek 云端", model: "deepseek-flash" },
    ],
    workChoice: { key: "deepseek", touched: true },
  });
  config.adoptDefaultChatModel("mock");
  assert.equal(chatChoice.key, "deepseek", "工作区选过 DeepSeek 时，对话区不再回落宿主默认 mock");
});

test("an untouched chat follows the host default when work never chose", () => {
  const { config, chatChoice } = harness({ workChoice: { key: "mock", touched: false } });
  config.adoptDefaultChatModel("kimi");
  assert.equal(chatChoice.key, "kimi");
});

test("an untouched chat keeps the host default when the work model is unavailable", () => {
  const { config, chatChoice } = harness({ workChoice: { key: "myep", touched: true } });
  config.adoptDefaultChatModel("mock");
  assert.equal(chatChoice.key, "mock");
});

test("default radio comes from the shared catalog, not a hardcoded list", () => {
  const { config, els } = harness({
    models: [
      { key: "mock", available: true, label: "offline-mock", model: "mock" },
      { key: "kimi", available: true, label: "Kimi 云端", model: "kimi-k2.6" },
      { key: "myep", available: false, label: "My EP", model: "gpt-x", reason: "缺少 base_url" },
    ],
    chatConfig: { version: "fcode.chat-config/v1", providers: { myep: { label: "My EP" } }, default_model: "mock" },
  });
  config.renderChatConfig(false);
  const html = els["chatcfg-default"].innerHTML;
  assert.match(html, /全局默认模型/);
  assert.doesNotMatch(html, /默认对话模型/);
  assert.match(html, /data-chatcfg-default="myep"/);
  assert.match(html, /data-chatcfg-default="myep" disabled title="缺少 base_url"/, "不可用的目录项禁用并带原因");
  const cards = els["chatcfg-cards"].innerHTML;
  assert.match(cards, /data-chatcfg-card="myep"/, "自定义端点有卡");
  assert.match(cards, /data-chatcfg-delete="myep"/, "自定义端点可删除");
  assert.match(cards, /data-chatcfg-add>/, "有新增端点表单");
  assert.doesNotMatch(cards, /data-chatcfg-delete="kimi"/, "内置端点不可删除");
  assert.match(cards, /<code class="chatcfg-key">myep<\/code>/, "自定义卡显示 key");
});

test("rendered dynamic text is escaped", () => {
  const { config, els } = harness({
    models: [
      { key: "mock", available: true, label: "offline-mock", model: "mock" },
      { key: "evil", available: false, label: '<img src=x onerror=alert(1)>', model: "m", reason: "缺少 base_url" },
    ],
    chatConfig: { version: "fcode.chat-config/v1", providers: { evil: { label: "<b>bad</b>" } }, default_model: "mock" },
  });
  config.renderChatConfig(false);
  const all = els["chatcfg-default"].innerHTML + els["chatcfg-cards"].innerHTML;
  assert.doesNotMatch(all, /<img src=x/);
  assert.doesNotMatch(all, /<b>bad<\/b>/);
  assert.match(all, /&lt;b&gt;bad&lt;\/b&gt;/);
});

test("chat model menu shows two effort levels only for a supported, available model", () => {
  const { config, els, chatChoice } = harness();
  config.renderChatModelMenu();
  const menu = els["chat-model-menu"];
  assert.doesNotMatch(menu.innerHTML, /data-chatmodel-effort-toggle/);

  chatChoice.key = "kimi";
  chatChoice.effort = "low";
  config.renderChatModelMenu();
  assert.match(menu.innerHTML, /data-chatmodel-pick="kimi" aria-pressed="true"/);
  assert.match(menu.innerHTML, /kimi-k3\.1-pro/);
  assert.match(menu.innerHTML, /data-chatmodel-effort-toggle aria-expanded="false"/);
  assert.match(menu.innerHTML, /data-chatmodel-effort-pick="medium" aria-pressed="true">标准/);
  assert.match(menu.innerHTML, /data-chatmodel-effort-pick="high" aria-pressed="false">极致/);
  assert.doesNotMatch(menu.innerHTML, /进阶|data-chatmodel-effort-pick="low"/);

  config.toggleChatModelEffort();
  assert.match(menu.innerHTML, /data-chatmodel-effort-toggle aria-expanded="true"/);
  config.pickChatModelEffort("high");
  assert.equal(chatChoice.effort, "high");
  assert.match(menu.innerHTML, /data-chatmodel-effort-toggle aria-expanded="false"/);
  assert.match(menu.innerHTML, /data-chatmodel-effort-pick="high" aria-pressed="true">极致/);

  chatChoice.key = "mock";
  config.pickChatModelEffort("medium");
  config.renderChatModelMenu();
  assert.equal(chatChoice.effort, "high");
  assert.doesNotMatch(menu.innerHTML, /data-chatmodel-effort-toggle/);
  assert.match(menu.innerHTML, /data-chatmodel-settings/);
});

test("saving a custom provider posts its fields", async () => {
  const { config, posts, els, setFetch, toasts } = harness({
    models: [
      { key: "mock", available: true, label: "offline-mock", model: "mock" },
      { key: "myep", available: true, label: "My EP", model: "gpt-x" },
    ],
    chatConfig: {
      version: "fcode.chat-config/v1",
      providers: { myep: { label: "My EP", base_url: "http://127.0.0.1:9/v1", model: "gpt-x" } },
      default_model: "mock",
    },
  });
  els["chatcfg-myep-base_url"] = { id: "chatcfg-myep-base_url", innerHTML: "", value: "http://127.0.0.1:9/v1", dataset: {}, textContent: "", isConnected: true, type: "text" };
  els["chatcfg-myep-model"] = { id: "chatcfg-myep-model", innerHTML: "", value: "gpt-x", dataset: {}, textContent: "", isConnected: true, type: "text" };
  setFetch(() => ({ ok: true, json: async () => SNAPSHOT }));
  await config.saveChatConfig("myep");
  const call = posts.find(p => p.url === "/api/settings/model-config");
  assert.ok(call, "保存走共享配置端点");
  assert.equal(call.body.provider, "myep");
  assert.equal(call.body.values.base_url, "http://127.0.0.1:9/v1");
  assert.equal(call.body.values.model, "gpt-x");
  assert.match(toasts.at(-1), /已保存/);
});

test("adding a custom endpoint posts the key with price audit fields and clears the form", async () => {
  const { config, posts, els, setFetch, toasts } = harness();
  for (const [id, value] of [
    ["chatcfg-add-key", "MyEp"], ["chatcfg-add-label", "我的端点"],
    ["chatcfg-add-base_url", "http://127.0.0.1:9/v1"], ["chatcfg-add-model", "gpt-x"],
    ["chatcfg-add-input_price_microusd_per_mtok", "0"],
    ["chatcfg-add-output_price_microusd_per_mtok", "0"],
    ["chatcfg-add-price_as_of", "not-applicable"],
    ["chatcfg-add-price_source", "operator-declared"],
    ["chatcfg-add-min_interval_seconds", "0"],
    ["chatcfg-add-max_completion_tokens", "2048"],
    ["chatcfg-add-supports_effort", "0"],
  ]) els[id] = { id, innerHTML: "", value, dataset: {}, textContent: "", isConnected: true, type: id === "chatcfg-add-api_key" ? "password" : "text" };
  setFetch(() => ({ ok: true, json: async () => SNAPSHOT }));
  await config.addChatConfigProvider();
  const call = posts.find(p => p.url === "/api/settings/model-config");
  assert.ok(call, "新增走共享配置端点");
  assert.equal(call.body.provider, "myep");
  assert.equal(call.body.values.base_url, "http://127.0.0.1:9/v1");
  assert.equal(call.body.values.model, "gpt-x");
  assert.equal(call.body.values.price_as_of, "not-applicable");
  assert.equal(call.body.values.price_source, "operator-declared");
  assert.equal(call.body.values.input_price_microusd_per_mtok, "0");
  assert.equal(els["chatcfg-add-key"].value, "myendpoint", "成功后表单回到默认值");
  assert.match(toasts.at(-1), /已添加自定义端点 myep/);
});

test("adding rejects reserved or non-alphanumeric keys without a POST", async () => {
  for (const key of ["kimi", "my ep", "my-ep"]) {
    const { config, posts, els, toasts } = harness();
    els["chatcfg-add-key"] = { id: "chatcfg-add-key", innerHTML: "", value: key, dataset: {}, textContent: "", isConnected: true, type: "text" };
    els["chatcfg-add-base_url"] = { id: "chatcfg-add-base_url", innerHTML: "", value: "http://127.0.0.1:9/v1", dataset: {}, textContent: "", isConnected: true, type: "text" };
    els["chatcfg-add-model"] = { id: "chatcfg-add-model", innerHTML: "", value: "m", dataset: {}, textContent: "", isConnected: true, type: "text" };
    await config.addChatConfigProvider();
    assert.equal(posts.length, 0, `${key} 不应发请求`);
    assert.match(toasts.at(-1), /端点 Key 只能是 ASCII 字母数字/);
  }
});

test("deleting a custom provider posts delete_provider and adopts the fallback default", async () => {
  const { config, posts, work, setFetch, toasts } = harness({
    models: [
      { key: "mock", available: true, label: "offline-mock", model: "mock" },
      { key: "myep", available: true, label: "My EP", model: "gpt-x" },
    ],
    chatConfig: {
      version: "fcode.chat-config/v1",
      providers: { myep: { label: "My EP", base_url: "http://127.0.0.1:9/v1", model: "gpt-x" } },
      default_model: "myep",
    },
  });
  setFetch(() => ({ ok: true, json: async () => ({ ...SNAPSHOT, default: "mock" }) }));
  await config.deleteChatConfigProvider("myep");
  const call = posts.find(p => p.url === "/api/settings/model-config");
  assert.ok(call);
  assert.equal(call.body.provider, "myep");
  assert.equal(call.body.delete_provider, true);
  assert.deepEqual(work, ["mock"], "默认回落 mock 时同步 Work 徽章");
  assert.match(toasts.at(-1), /已删除自定义端点 myep · 全局默认回落 mock/);
});

test("built-in providers cannot be deleted through the settings path", async () => {
  const { config, posts } = harness();
  await config.deleteChatConfigProvider("kimi");
  assert.equal(posts.length, 0);
});

test("the vision card renders, saves and reports a connectivity probe", async () => {
  const visionConfig = {
    version: "fcode.chat-config/v1",
    providers: {},
    default_model: "mock",
    vision: {
      base_url: "https://vision.example/v1",
      model: "vl-1",
      api_key_set: true,
      api_key_masked: "sup…cret",
      input_price_microusd_per_mtok: "1000000",
      output_price_microusd_per_mtok: "2000000",
      price_as_of: "2026-11-30",
    },
  };
  const { config, els, posts, setFetch, toasts } = harness({ chatConfig: visionConfig });
  els["chatcfg-default"] = { innerHTML: "" };
  els["chatcfg-cards"] = { innerHTML: "" };
  config.renderChatConfig();
  const html = els["chatcfg-cards"].innerHTML;
  assert.match(html, /视觉模型/);
  assert.match(html, /chatcfg-vision-base_url/);
  assert.match(html, /chatcfg-vision-model/);
  assert.match(html, /data-chatcfg-test="vision"/);
  assert.match(html, /已配置 · vl-1/);
  assert.doesNotMatch(html, /sup…cret<\/span>/);

  els["chatcfg-vision-model"] = { id: "chatcfg-vision-model", value: "vl-2", innerHTML: "", dataset: {}, textContent: "", isConnected: true, type: "text" };
  setFetch(call => {
    if (call.url.endsWith("/test")) {
      return { ok: true, json: async () => ({
        ok: true, provider: "vision", model: "vl-2", latency_ms: 88, answer: "yes",
      }) };
    }
    return { ok: true, json: async () => ({
      config: { ...visionConfig, vision: { ...visionConfig.vision, model: "vl-2" } },
      models: SNAPSHOT.models,
      default: "mock",
    }) };
  });
  await config.testChatConfig("vision");
  const save = posts.find(p => p.url === "/api/settings/model-config");
  assert.equal(save.body.provider, "vision");
  assert.equal(save.body.values.model, "vl-2");
  assert.equal(save.body.values.api_key, undefined, "留空的密钥不会被重写");
  assert.match(toasts.at(-1), /连接成功 · vl-2 · 88 ms · 回答 yes/);
});

test("custom model cards render their source badge and source toggle", () => {
  const { config, els } = harness({
    models: [
      { key: "mock", available: true, label: "offline-mock", model: "mock", kind: "mock" },
      { key: "myapi", available: true, label: "Vendor X", model: "vx-1", kind: "api" },
      { key: "mylocal", available: true, label: "本机 Ollama", model: "qwen3:8b", kind: "local" },
    ],
    chatConfig: {
      version: "fcode.chat-config/v1",
      providers: {
        myapi: { kind: "api", label: "Vendor X", base_url: "https://api.vendorx.example/v1", model: "vx-1" },
        mylocal: { kind: "local", label: "本机 Ollama", base_url: "http://127.0.0.1:11434/v1", model: "qwen3:8b" },
      },
      default_model: "mock",
    },
  });
  config.renderChatConfig(false);
  const cards = els["chatcfg-cards"].innerHTML;
  assert.match(cards, /id="chatcfg-myapi-kind-badge"[^>]*>API 厂商</);
  assert.match(cards, /id="chatcfg-mylocal-kind-badge"[^>]*>本地模型</);
  assert.match(cards, /data-chatcfg-card-kind="local" data-chatcfg-card-provider="mylocal"/);
  assert.match(cards, /id="chatcfg-mylocal-row-input_price_microusd_per_mtok" hidden/);
  assert.doesNotMatch(cards, /id="chatcfg-myapi-row-input_price_microusd_per_mtok" hidden/);
  assert.match(cards, /data-chatcfg-add-kind="api"/);
  assert.match(cards, /data-chatcfg-add-kind="local"/);
  assert.match(cards, /data-chatcfg-preset="ollama"/);
  assert.match(cards, /data-chatcfg-preset="openai"/);
});

test("adding a local model posts zero-cost audit fields without prices", async () => {
  const { config, posts, els, setFetch, toasts } = harness();
  for (const [id, value] of [
    ["chatcfg-add-key", "MyLocal"], ["chatcfg-add-label", "本机 Ollama"],
    ["chatcfg-add-base_url", "http://127.0.0.1:11434/v1"], ["chatcfg-add-model", "qwen3:8b"],
  ]) els[id] = { id, innerHTML: "", value, dataset: {}, textContent: "", isConnected: true, type: "text" };
  config.setAddChatKind("local");
  assert.equal(els["chatcfg-add-input_price_microusd_per_mtok"].value, "0");
  assert.equal(els["chatcfg-add-price_source"].value, "local-not-billed");
  assert.equal(els["chatcfg-add-row-input_price_microusd_per_mtok"].hidden, true);
  setFetch(() => ({ ok: true, json: async () => SNAPSHOT }));
  await config.addChatConfigProvider();
  const call = posts.find(p => p.url === "/api/settings/model-config");
  assert.equal(call.body.provider, "mylocal");
  assert.equal(call.body.values.kind, "local");
  assert.equal(call.body.values.input_price_microusd_per_mtok, "0");
  assert.equal(call.body.values.output_price_microusd_per_mtok, "0");
  assert.equal(call.body.values.price_as_of, "not-applicable");
  assert.equal(call.body.values.price_source, "local-not-billed");
  assert.match(toasts.at(-1), /已添加自定义端点 mylocal/);
});

test("presets fill endpoint defaults and switch the add form source", () => {
  const { config, els } = harness();
  for (const id of ["chatcfg-add-key", "chatcfg-add-label", "chatcfg-add-base_url", "chatcfg-add-model"]) {
    els[id] = { id, innerHTML: "", value: "", dataset: {}, textContent: "", isConnected: true, type: "text" };
  }
  config.applyChatPreset("vllm");
  assert.equal(els["chatcfg-add-key"].value, "vllm");
  assert.equal(els["chatcfg-add-label"].value, "vLLM");
  assert.equal(els["chatcfg-add-base_url"].value, "http://127.0.0.1:8000/v1");
  assert.equal(els["chatcfg-add-row-input_price_microusd_per_mtok"].hidden, true);
  config.applyChatPreset("openai");
  assert.equal(els["chatcfg-add-key"].value, "openai", "预设 key 可被另一个预设替换");
  assert.equal(els["chatcfg-add-base_url"].value, "https://api.openai.com/v1");
  assert.equal(els["chatcfg-add-row-input_price_microusd_per_mtok"].hidden, false);
});

test("testing a custom provider saves the card values first and reports the reply", async () => {
  const { config, posts, els, setFetch, toasts } = harness({
    models: [
      { key: "mock", available: true, label: "offline-mock", model: "mock", kind: "mock" },
      { key: "myapi", available: true, label: "Vendor X", model: "vx-2", kind: "api" },
    ],
    chatConfig: {
      version: "fcode.chat-config/v1",
      providers: { myapi: { kind: "api", label: "Vendor X", base_url: "https://api.vendorx.example/v1", model: "vx-2" } },
      default_model: "mock",
    },
  });
  els["chatcfg-myapi-model"] = { id: "chatcfg-myapi-model", value: "vx-2", innerHTML: "", dataset: {}, textContent: "", isConnected: true, type: "text" };
  setFetch(call => {
    if (call.url.endsWith("/test")) {
      return { ok: true, json: async () => ({ ok: true, provider: "myapi", model: "vx-2", latency_ms: 42, reply: "OK" }) };
    }
    return { ok: true, json: async () => ({ config: { providers: {} }, models: SNAPSHOT.models, default: "mock" }) };
  });
  await config.testChatConfig("myapi");
  const save = posts.find(p => p.url === "/api/settings/model-config");
  assert.equal(save.body.provider, "myapi");
  assert.equal(save.body.values.model, "vx-2");
  assert.match(toasts.at(-1), /连接成功 · vx-2 · 42 ms · 回答 OK/);
});

test("chat model menu labels local models as local", () => {
  const { config, els } = harness({
    models: [
      { key: "mock", available: true, label: "offline-mock", model: "mock", kind: "mock" },
      { key: "mylocal", available: true, label: "本机 Ollama", model: "qwen3:8b", kind: "local" },
      { key: "kimi", available: true, label: "Kimi 云端", model: "kimi-k2.6", kind: "api" },
    ],
  });
  config.renderChatModelMenu();
  const html = els["chat-model-menu"].innerHTML;
  assert.match(html, /qwen3:8b/);
  assert.match(html, /本地模型 · 本机 Ollama/);
  assert.match(html, /Kimi 云端/);
});

test("provider navigation groups built-ins, customs and tool models, selecting one detail", () => {
  const { config, els } = harness({
    models: [
      { key: "mock", available: true, label: "offline-mock", model: "mock", kind: "mock" },
      { key: "kimi", available: true, label: "Kimi 云端", model: "kimi-k2.6", kind: "api" },
      { key: "myep", available: true, label: "My EP", model: "gpt-x", kind: "api" },
    ],
    chatConfig: {
      version: "fcode.chat-config/v1",
      providers: { myep: { label: "My EP", base_url: "http://127.0.0.1:9/v1", model: "gpt-x" } },
      default_model: "kimi",
    },
  });
  config.renderChatConfig(false);
  const nav = els["chatcfg-nav"].innerHTML;
  assert.match(nav, /内置供应商/);
  assert.match(nav, /自定义供应商/);
  assert.match(nav, /工具模型/);
  assert.match(nav, /data-chatcfg-select="kimi"/);
  assert.match(nav, /data-chatcfg-select="myep"/);
  assert.match(nav, /data-chatcfg-select="vision"/);
  let cards = els["chatcfg-cards"].innerHTML;
  assert.match(cards, /data-chatcfg-card="kimi">/, "初始选中全局默认所属供应商");
  assert.match(cards, /data-chatcfg-card="myep" hidden>/, "未选中的供应商详情隐藏");
  assert.match(cards, /data-chatcfg-card="vision" hidden>/);
  assert.match(cards, /chatcfg-myep-price-group/);
  config.selectChatConfigProvider("myep");
  cards = els["chatcfg-cards"].innerHTML;
  assert.match(cards, /data-chatcfg-card="myep">/);
  assert.match(cards, /data-chatcfg-card="kimi" hidden>/);
  assert.match(els["chatcfg-nav"].innerHTML, /class="chatcfg-nav-item is-active" data-chatcfg-select="myep"/);
});

test("add provider panel opens from the toolbar action and cancels back to the selected provider", () => {
  const { config, els } = harness({
    chatConfig: { version: "fcode.chat-config/v1", providers: {}, default_model: "mock" },
  });
  config.renderChatConfig(false);
  assert.match(els["chatcfg-cards"].innerHTML, /data-chatcfg-add-card hidden>/);
  assert.match(els["chatcfg-cards"].innerHTML, /data-chatcfg-card="kimi">/, "默认模型为离线 mock 时回落到第一项内置供应商");
  config.openAddChatConfig();
  let cards = els["chatcfg-cards"].innerHTML;
  assert.match(cards, /data-chatcfg-add-card>/);
  assert.match(cards, /data-chatcfg-card="kimi" hidden>/);
  assert.match(els["chatcfg-nav"].innerHTML, /data-chatcfg-select="kimi" aria-current="false"/);
  config.closeAddChatConfig();
  cards = els["chatcfg-cards"].innerHTML;
  assert.match(cards, /data-chatcfg-add-card hidden>/);
  assert.match(cards, /data-chatcfg-card="kimi">/);
});

test("connection test shows inline state in the provider detail and still toasts", async () => {
  const { config, els, setFetch, toasts } = harness({
    models: [
      { key: "mock", available: true, label: "offline-mock", model: "mock" },
      { key: "kimi", available: true, label: "Kimi 云端", model: "kimi-k2.6" },
    ],
    chatConfig: { version: "fcode.chat-config/v1", providers: {}, default_model: "kimi" },
  });
  setFetch(call => call.url.endsWith("/test")
    ? { ok: false, status: 500, json: async () => ({ ok: false, message: "HTTP 500" }) }
    : { ok: true, json: async () => SNAPSHOT });
  const ok = await config.testChatConfig("kimi");
  assert.equal(ok, false);
  assert.match(els["chatcfg-cards"].innerHTML, /class="chatcfg-test-result fail"[^>]*>连接失败：HTTP 500</);
  assert.match(toasts.at(-1), /测试失败：HTTP 500/);
});
