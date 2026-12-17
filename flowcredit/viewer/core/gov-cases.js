import { esc } from "./format.js";

export async function readGovJson(url, options = {}) {
  const res = await fetch(url, {cache:"no-store", ...options});
  const body = await res.json();
  if (!res.ok) throw new Error(body.error || `HTTP ${res.status}`);
  return body;
}

const time = iso => new Date(iso).toLocaleString("zh-CN", {hour12:false});
const status = {sampled:"摘要相符", changed:"文件已变更", unknown:"未知", unverified:"未通过检查"};

export function caseHtml(item) {
  const ev = item.evidence;
  const outcome = {succeeded:"已完成", failed:"执行失败", stopped:"已停止", denied:"已拒绝", cancelled:"已取消", error:"异常"};
  const files = ev.artifacts.map(file => `<li><code>${esc(file.path)}</code> · ${esc(file.note)}</li>`).join("");
  const history = item.history.map(row => `<li>${esc(time(row.at))} · ${esc(row.trace.slice(0,12) || "无轨迹")} ·
    ${esc(row.artifacts.map(key => status[key] || "未知").join("、") || "无原件记录")}</li>`).join("");
  return `<section class="gov-case" data-case-id="${esc(item.id)}" aria-label="Work 交付复核">
    <div class="gov-case-line"><strong>交付复核 · ${esc(item.state)}</strong>
      <button class="gov-wb-button quiet" data-case-open="${esc(item.id)}" data-recheck>重新核验</button></div>
    <h2>${esc(ev.objective || item.id)}</h2>
    <p>Work 结果 · ${esc(outcome[ev.status] || ev.status)} ${esc(ev.failure)}　${ev.chain === "intact" ? "事件链与任务记录一致" : "未能核实事件链与任务记录"}</p>
    ${files ? `<ul>${files}</ul>` : "<p>没有可核对的交付文件。</p>"}
    <p>以上为上次核验快照。文件检查不能证明内容符合需求。</p>
    <strong>建议复核步骤</strong>
    <ol>${ev.plan.map(step => `<li>${esc(step)}</li>`).join("")}</ol>
    <details data-activity-key="case-${esc(item.id)}"><summary>核验历史与摘要 · 最近 ${item.history.length} 次</summary>
      <p>运行编号　${esc(item.id)}<br>轨迹摘要　${esc(ev.trace || "未知")}<br>链头　${esc(ev.head || "未知")}</p>
      <ol>${history}</ol></details>
    <div class="gov-case-line"><button class="gov-wb-button quiet" data-run-open="${esc(item.id)}">返回 Work 运行</button>
      <button class="gov-wb-button quiet" data-case-home>查看其他案例</button></div>
  </section>`;
}

export async function loadCases(host, offset = 0) {
  const ticket = host._request = Symbol();
  host.textContent = "正在读取复核记录…";
  try {
    const data = await readGovJson("/api/gov/cases?offset=" + offset);
    if (host._request !== ticket) return;
    const rows = data.items.map(item => `<button class="gov-case-row" data-case-open="${esc(item.id)}">
      <span>${esc(item.title)}<small>${esc(item.id)} · ${esc(time(item.updated))}</small></span>
      <b>${esc(item.state)}</b></button>`).join("");
    host.innerHTML = (rows || "<p>在已结束的 Work 运行中选择「交给治理复核」。</p>") +
      (offset ? `<button class="gov-wb-button quiet" data-case-page="${offset-20}">上一页</button>` : "") +
      (data.more ? `<button class="gov-wb-button quiet" data-case-page="${offset+20}">下一页</button>` : "");
  } catch {
    if (host._request === ticket) host.innerHTML = '<button class="gov-wb-button quiet" data-case-page="0">读取失败，重新加载</button>';
  }
}
