/* Chat message rendering: pure functions over one message projection.
 *
 * State (which message is being edited) is passed in, so the renderer can be
 * tested with the Node runner and cannot read a global by accident.
 *
 * `extraHtml` is the slot for what belongs to this answer but is rendered by
 * someone else — today the execution card (core/run-card.js). It sits inside
 * the message so the card hugs its answer instead of floating in the thread.
 */

import { esc, num } from "./format.js";
import { renderAssistantMarkdown } from "./dynamic-components.js";
import { aiAvatarHtml, avatarStateFor } from "./ai-avatar.js";
import { displayText, messageDisplayLimit, limitedMessageHtml } from "./render-budget.js";
import { conversationHtml, fileReceiptsHtml } from "./conversation.js";
import { toolCardHtml } from "./tool-card.js";
import { chatActivityHtml, chatLivePhase } from "./chat-live.js";
import { chatVisibleText } from "./chat-format.js";

export { chatVisibleText };

/* opts.actions === false：只渲染消息本体，不渲染 Chat 区专属操作行
   （编辑 / 转为委托 / 复制 / 重新生成）。治理对话框复用同一套头像、思考
   过程与工具卡，但这些动作绑的是 Chat 线程，不能出现在治理线程里。 */
export function chatMessageHtml(message, editingId = null, extraHtml = "", opts = {}) {
  const id = esc(message.id);
  const streaming = message.status === "streaming";
  const showActions = opts.actions !== false;
  const extraActionsHtml = String(opts.extraActionsHtml || "");
  /* W1 工作区命令卡：本地消息（不 POST、不进模型上下文），cardHtml 由
     core/workspace-cards.js 生成（内部已转义，此处不再处理）。 */
  if (message.role === "wcard") {
    return `<div class="chat-msg wcard-msg" data-msg-id="${id}">${message.cardHtml || ""}</div>`;
  }
  if (message.role === "user") {
    if (editingId === message.id) {
      return `<div class="chat-msg user editing" data-msg-id="${id}">
        <div class="chat-edit-box">
          <textarea id="chat-edit-input" class="chat-edit-input">${esc(message.text)}</textarea>
          <div class="chat-msg-actions always">
            <button class="chat-act" type="button" data-chat-cancel>取消</button>
            <button class="chat-act strong" type="button" data-chat-save="${id}">保存并重新生成</button>
          </div>
        </div>
      </div>`;
    }
    const files = (message.attachments || [])
      .map(file => `<span class="chat-file">${esc(file.name || "")}</span>`).join("");
    const userActions = showActions
      ? `<div class="chat-msg-actions">
        <button class="chat-act" type="button" data-chat-edit="${id}">编辑</button>
        <button class="chat-act" type="button" data-chat-delegate="${id}">转为委托</button>
      </div>` : "";
    // Kimi-style: the message stream carries no avatars. The bubble's
    // alignment is the identity; the expressive mark lives in the empty state.
    return `<div class="chat-msg user" data-msg-id="${id}">
      <div class="chat-msg-row user-row">
        <div class="chat-bubble">${esc(message.text)}${files ? `<div class="chat-files">${files}</div>` : ""}</div>
      </div>
      ${userActions}
    </div>`;
  }
  const actions = [];
  if (!streaming && showActions) {
    actions.push(`<button class="chat-act" type="button" data-chat-copy="${id}">复制</button>`);
    if (message.status !== "error") {
      actions.push(`<button class="chat-act" type="button" data-chat-regen="${id}">重新生成</button>`);
    }
  }
  const error = message.error && message.error.message
    ? `<div class="chat-error">${esc(message.error.code || "CHAT_FAILED")} · ${esc(displayText(message.error.message, 4000))}</div>`
    : "";
  const wait = streaming && message.waiting
    ? `<div class="chat-wait">等待 ${esc(message.waiting)} 秒额度窗口…</div>`
    : "";
  const activity = chatActivityHtml(message);
  const clock = streaming && Number.isFinite(message.liveSince)
    ? `<span class="fc-clock" data-live-since="${message.liveSince}" aria-live="off">已用 ${Math.max(0, Math.floor((Date.now() - message.liveSince) / 1000))} 秒</span>` : "";
  // 元数据并入操作行:每条回答底部只留一条安静碎行(悬停显现),
  // 不再「思考过程 / 元数据 / 操作」三层竖排。
  const usage = message.usage && message.usage.total_tokens
    ? `<span class="chat-meta inline">${num(message.usage.total_tokens)} tokens · ${num(message.usage.cost_microusd)} µUSD${message.receipt_ref ? " · 已签收据" : ""}</span>`
    : "";
  const stopped = message.status === "cancelled"
    ? `<span class="chat-meta inline">已停止生成</span>` : "";
  // Agentic chat：有 blocks 的消息按「文本 → 工具卡 → 文本」顺序渲染；
  // 旧消息没有 blocks，保持单段 Markdown。协议块不进入富文本或限长预览。
  const visibleText = chatVisibleText(message.text, { streaming });
  const visibleBlocks = (Array.isArray(message.blocks) ? message.blocks : [])
    .map(block => block?.type === "text" ? { ...block, text: chatVisibleText(block.text, { streaming }) } : block)
    .filter(Boolean)
    .map(b => b.type === "tool" && !streaming && ["running","awaiting"].includes(b.status)
      ? { ...b, status: "unknown", approval: null } : b);
  const projected = { ...message, text: visibleText, blocks: visibleBlocks };
  const limit = messageDisplayLimit(projected);
  const body = limit
    // The display budget may omit ordinary tool cards, but the file-write
    // receipts are delivery evidence: they stay, computed over every block.
    ? limitedMessageHtml(projected, limit, toolCardHtml) + fileReceiptsHtml(visibleBlocks)
    : conversationHtml(projected, visibleBlocks, renderAssistantMarkdown, chatLivePhase(message));
  return `<div class="chat-msg assistant${streaming ? " streaming" : ""}${message.status === "cancelled" ? " cancelled" : ""}" data-msg-id="${id}" data-live-phase="${chatLivePhase(message)}"${streaming ? ' data-streaming="1"' : ""}>
    <div class="chat-msg-row">${aiAvatarHtml(avatarStateFor(message), 32)}<div class="chat-blocks">${body}</div></div>
    ${wait}${streaming ? `<div class="fc-live-line">${activity}${clock}</div>` : ""}${error}${extraHtml}
    ${(actions.length || usage || stopped || extraActionsHtml) ? `<div class="chat-msg-actions">${usage}${stopped}${actions.join("")}${extraActionsHtml}</div>` : ""}
  </div>`;
}
