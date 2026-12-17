/* DR-02: conservative streaming Markdown. Stable blank-line boundaries
 * outside literal triple-backtick fences are independent under chat-format.js.
 * Retain its semantics and escaping; never accept model-supplied HTML.
 * Cache belongs to the concrete DOM container, not conversation identity.
 */
import { renderMarkdown } from "./chat-format.js";

const states = new WeakMap();

export function stableMarkdownEnd(raw, start = 0) {
  let end = start, fenced = false, pos = start;
  while (pos < raw.length) {
    const nl = raw.indexOf("\n", pos);
    if (nl < 0) break;
    const line = raw.slice(pos, nl);
    const fences = line.match(/```/g);
    if (fences && fences.length % 2) fenced = !fenced;
    if (!fenced && !line.trim()) end = nl + 1;
    pos = nl + 1;
  }
  return end;
}

function fragment(body, html) {
  const template = body.ownerDocument.createElement("template");
  template.innerHTML = html;
  return template.content;
}

export function patchStreamingMarkdown(body, value, render = renderMarkdown) {
  const raw = String(value || "");
  let old = states.get(body);
  const intact = old && old.render === render && body.childNodes.length === old.total
    && (!old.count || body.childNodes[old.count - 1] === old.anchor);
  if (!intact || !raw.startsWith(old.raw)) old = null;
  if (old && raw === old.raw) return;
  const from = old?.end || 0, count = old?.count || 0;
  const end = stableMarkdownEnd(raw, from);
  const stable = raw.slice(from, end), tail = raw.slice(end);
  const stableFragment = fragment(body, stable.trim() ? render(stable) : "");
  const added = stableFragment.childNodes.length;
  const totalStable = count + added;
  // renderMarkdown's empty placeholder is only valid for an entirely empty answer.
  const tailFragment = fragment(body, tail.trim() || !totalStable ? render(tail) : "");
  stableFragment.append(tailFragment);
  // Reuse the common leading nodes of the old mutable suffix, including
  // nodes that just became stable. Preserve their selection/identity.
  let cursor = body.childNodes[count] || null;
  let next = stableFragment.firstChild;
  while (cursor && next && cursor.isEqualNode(next)) {
    cursor = cursor.nextSibling;
    next = next.nextSibling;
  }
  while (cursor) {
    const following = cursor.nextSibling;
    cursor.remove();
    cursor = following;
  }
  if (next) {
    const append = body.ownerDocument.createDocumentFragment();
    while (next) {
      const following = next.nextSibling;
      append.append(next);
      next = following;
    }
    body.append(append);
  }
  states.set(body, { raw, end, count: totalStable, total: body.childNodes.length,
    anchor: body.childNodes[totalStable - 1] || null, render });
}
