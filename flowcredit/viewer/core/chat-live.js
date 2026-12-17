/* Shared live-message projection for Work Chat and Governance Chat.
 * The phase is derived only from received SSE state. A phase change needs a
 * structural render; deltas inside one phase can patch the existing DOM.
 */
import { chatVisibleText, renderMarkdown } from "./chat-format.js";
import { reasoningParts } from "./conversation.js";
import { patchStreamingMarkdown } from "./incremental-markdown.js";

export function chatLivePhase(message = {}) {
  if (message.status !== "streaming") return message.status || "ok";
  if (message.waiting) return "quota";
  const blocks = Array.isArray(message.blocks) ? message.blocks : [];
  if (blocks.some(b => b.type === "tool" && ["running", "awaiting"].includes(b.status))) return "tool";
  if (message.liveEvent === "reasoning" && message.reasoning) return "reasoning";
  const last = blocks[blocks.length - 1];
  if (last?.type === "tool") {
    return ["running", "awaiting"].includes(last.status) ? "tool" : "waiting";
  }
  if ((last?.type === "text" && last.text) || message.text) return "output";
  if (message.reasoning) return "reasoning";
  return "connecting";
}

export function chatActivityHtml(message = {}) {
  if (message.status !== "streaming" || message.waiting) return "";
  const phase = chatLivePhase(message);
  if (phase === "connecting" || phase === "waiting") {
    const label = phase === "waiting" ? "等待模型继续" : "正在连接";
    return `<div class="chat-activity" data-chat-activity="${phase}" role="status" aria-live="polite">
      <span class="chat-typing" aria-hidden="true"><span class="chat-typing-dots"><i></i><i></i><i></i><i></i><i></i></span></span>
      <span class="chat-activity-label">${label}</span>
    </div>`;
  }
  if (phase === "output") {
    return `<div class="chat-activity is-output" data-chat-activity="output" role="status" aria-live="polite">
      <span class="chat-output-pulse" aria-hidden="true"></span><span class="chat-activity-label">正在输出</span>
    </div>`;
  }
  // Reasoning and tool phases already have their own visible live rows.
  return "";
}

/* Return false when the message changed shape and its owner must re-render.
 * Otherwise retain the article, details, selection and focus, updating only
 * the mutable reasoning/Markdown/quota leaves. */
export function patchChatLiveMessage(node, message, render = renderMarkdown) {
  if (!node || !message || node.dataset.msgId !== message.id) return false;
  if (node.dataset.livePhase !== chatLivePhase(message)) return false;

  if (node.dataset.livePhase === "reasoning") {
    const parts = reasoningParts(message);
    const index = [...parts.keys()].at(-1);
    const text = node.querySelector(`.chat-reasoning[data-reason-index="${index}"] .chat-reasoning-text`);
    if (!text) return false;
    const follow = text.scrollHeight - text.scrollTop - text.clientHeight < 24;
    const next = parts.get(index);
    if (next !== text.textContent) text.textContent = next;
    if (follow) text.scrollTop = text.scrollHeight;
    return true;
  }
  const bodies = node.querySelectorAll(".chat-blocks > .chat-md, .fc-steps > .chat-md");
  const streaming = message.status === "streaming";
  const expected = (Array.isArray(message.blocks) ? message.blocks : [])
    .filter(block => block.type === "text")
    .map(block => chatVisibleText(block.text || "", { streaming }))
    .filter(Boolean);
  if (bodies.length !== expected.length) return false;
  // Only the tail is mutable. Earlier rich blocks can contain code selections.
  if (bodies.length && node.dataset.livePhase === "output") {
    patchStreamingMarkdown(bodies[bodies.length - 1], expected.at(-1), render);
  }

  const wait = node.querySelector(".chat-wait");
  if (message.waiting) {
    if (!wait) return false;
    wait.textContent = `等待 ${message.waiting} 秒额度窗口…`;
  }
  return true;
}
