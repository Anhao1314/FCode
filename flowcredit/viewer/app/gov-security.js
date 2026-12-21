// Deliberately separate from the shared model picker, history and send queue.
const dialog = document.querySelector("#gov-security");
const get = name => dialog.querySelector("#gs-" + name);
const input = get("records");
const run = get("run");
const example = get("example");
const status = get("status");
let active;

function update() {
  const text = input.value;
  const oversized = text.split("\n").length > 40 || text.length > 3000 ||
    new TextEncoder().encode(text).length > 6000;
  status.textContent = oversized ? "记录过长，请分批研判。" : "";
  get("result").hidden = true;
  get("lines").replaceChildren();
  get("label").textContent = get("guidance").textContent = "";
  run.disabled = !text.trim() || oversized;
  example.disabled = !!text;
}

document.querySelector("#gov-security-open").addEventListener("click", () => {
  if (!dialog.open) dialog.showModal();
});
dialog.addEventListener("keydown", event => event.stopPropagation());
get("close").addEventListener("click", () => dialog.close());
dialog.addEventListener("close", () => {
  active?.abort();
  active = null;
  input.value = "";
  input.readOnly = false;
  update();
});
input.addEventListener("input", update);
example.addEventListener("click", () => {
  input.value = "09:00 员工甲账号连续登录失败 12 次\n09:01 账号锁定，等待身份复核";
  update();
  input.focus();
});

const errors = {
  400: "请检查行数、长度和不可见字符。",
  403: "请在运行 FCode 的本机打开专项。",
  422: "记录中含疑似模型指令，已暂停分诊。请人工复核原文，本次未调用模型。",
  429: "本机模型正在处理另一批记录，请稍后重试。",
  504: "本机研判超时，请缩短记录后重试。",
};
run.addEventListener("click", async () => {
  if (active || run.disabled) return;
  const controller = new AbortController();
  active = controller;
  const text = input.value;
  update();
  run.disabled = input.readOnly = true;
  status.textContent = "正在本机研判，首次加载模型可能需要一些时间…";
  try {
    const response = await fetch("/api/gov/security/review", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ text }), signal: controller.signal, redirect: "error",
    });
    if (!response.ok) {
      if (active === controller) status.textContent = errors[response.status] ||
        "本机模型不可用或结果未通过校验。请检查 Ollama 和模型版本，未切换其他模型。";
      return;
    }
    const data = await response.json();
    if (active !== controller || !dialog.open) return;
    const records = text.split("\n");
    const snippets = data.lines.map(n => {
      const row = document.createElement("p");
      row.textContent = "第 " + n + " 行 · " + records[n - 1];
      return row;
    });
    get("lines").replaceChildren(...snippets);
    get("label").textContent = data.label;
    get("guidance").textContent = data.guidance;
    get("result").hidden = false;
    status.textContent = "已完成 · " + data.model;
    get("result").scrollIntoView({ block: "nearest" });
  } catch {
    if (active === controller) status.textContent = "未取得本机结果，未切换其他模型。";
  } finally {
    if (active === controller) {
      active = null;
      run.disabled = input.readOnly = false;
    }
  }
});
