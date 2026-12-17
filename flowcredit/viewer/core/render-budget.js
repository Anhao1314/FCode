/* Display limits only. Never truncate the stored conversation or change
 * Runtime permissions, approval state, billing or tool history. */
import { esc } from "./format.js";

export const DISPLAY_LIMITS = Object.freeze({
  chars: 131072, lines: 4096, fences: 48, blocks: 96, reason: 16384,
  preview: 2400, tools: 12, inlineMarkers: 4096, inlineLine: 8192,
});

export function displayText(value, max) {
  const text = String(value ?? "");
  return text.length > max ? text.slice(0, max) + "\n…（显示已截断）" : text;
}

// Bound each assistant message across every text block; count both opening
// and closing fences. Treat malformed fences conservatively. Do not split or
// rewrite the original Markdown, which remains available through Copy.
export function messageDisplayLimit(message) {
  const blocks = Array.isArray(message.blocks) ? message.blocks : [];
  if (blocks.length > DISPLAY_LIMITS.blocks) return "内容块数量";
  const texts = blocks.length ? blocks.filter(b => b && b.type !== "tool").map(b => String(b.text ?? "")) : [String(message.text ?? "")];
  let chars = 0, lines = 0, fences = 0, markers = 0;
  for (const text of texts) {
    chars += text.length;
    if (chars > DISPLAY_LIMITS.chars) return "文本长度";
    lines += 1;
    for(let i=text.indexOf("\n"); i>=0; i=text.indexOf("\n",i+1)) {
      if (++lines > DISPLAY_LIMITS.lines) return "文本行数";
    }
    for(let i=text.indexOf("```"); i>=0; i=text.indexOf("```",i+3)) {
      if (++fences > DISPLAY_LIMITS.fences) return "富文本围栏数量";
    }
    // Bound inline parsing work and node amplification outside fenced code.
    // Plain long lines without markup remain readable.
    const parts = text.split("```");
    for (let part = 0; part < parts.length; part += 2) {
      for (const line of parts[part].split("\n")) {
        const inline = line.match(/[\[\]*`]|https?:\/\//g);
        if (!inline) continue;
        if (line.length > DISPLAY_LIMITS.inlineLine) return "单行富文本长度";
        markers += inline.length;
        if (markers > DISPLAY_LIMITS.inlineMarkers) return "行内富文本数量";
      }
    }
  }
  return "";
}

export function limitedMessageHtml(message, reason, renderTool) {
  const blocks = Array.isArray(message.blocks) ? message.blocks : [];
  const allTools = blocks.filter(b=>b && b.type==="tool");
  // Keep every outstanding approval, even when ordinary tool history is
  // omitted. This is a presentation budget, not an authorization policy.
  const recent = new Set(allTools.filter(b=>b.status!=="awaiting").slice(-DISPLAY_LIMITS.tools));
  const shown = allTools.filter(b=>b.status==="awaiting"||recent.has(b));
  const preview = displayText(message.text, DISPLAY_LIMITS.preview);
  return `<section class="chat-render-limit" role="note"><strong>已限制富文本显示</strong><p>${esc(reason)}超过单条消息的显示预算。回答原文未改动，生成结束后可复制。</p><pre>${esc(preview)}</pre><p>${allTools.length-shown.length} 个非待审批工具卡未显示；待审批项仍保留。</p></section>${shown.map(renderTool).join("")}`;
}
