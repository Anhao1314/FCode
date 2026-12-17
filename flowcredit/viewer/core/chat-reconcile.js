/* DR-04: message-keyed reconciliation; no provider/runtime authority.
 * Cache signatures are computed from message projections + rendered card.
 * Retain unchanged DOM, including expanded details and active inputs.
 */
const caches = new WeakMap();

// Remember explicit choices only. Automatic live expansion must not force
// the completed transcript open. A pending approval always wins.
export function captureDisclosures(root) {
  const key = el => JSON.stringify([el.closest("[data-msg-id]")?.dataset.msgId || "",
    el.dataset.activityKey || (el.hasAttribute("data-run-process") ? "run-process" : "browser-diff"),
    el.closest("[data-tool-call]")?.dataset.toolCall || ""]);
  const selector = "details[data-activity-key], details[data-run-process], details.chat-browser-diff";
  const state = new Map();
  for (const el of root.querySelectorAll(selector)) {
    if (el.dataset.touched || (!el.matches(".fc-chain, .chat-reasoning, [data-run-process]") && el.open)) {
      state.set(key(el), { open: el.open, touched: el.dataset.touched });
    }
  }
  return next => {
    for (const el of next.querySelectorAll(selector)) {
      const previous = state.get(key(el));
      if (!previous || el.dataset.approval) continue;
      el.open = previous.open;
      if (previous.touched) el.dataset.touched = "1";
    }
  };
}

export function reconcileChat(container, messages, { project, card, render, editingId = null }) {
  const keys = messages.map(m => String(m.id ?? ""));
  // An ambiguous identity must never hide a message.
  if (keys.some(k => !k) || new Set(keys).size !== keys.length) {
    container.innerHTML = messages.map(m => render(project(m), editingId, card(m))).join("");
    caches.delete(container);
    return;
  }
  const old = caches.get(container) || new Map();
  const next = new Map();
  let cursor = container.firstElementChild;
  for (let i = 0; i < messages.length; i++) {
    const m = messages[i], key = keys[i], projected = project(m), extra = card(m);
    const signature = JSON.stringify([projected, editingId === m.id, extra]);
    const prior = old.get(key);
    let node = prior?.node;
    if (!node || node.parentNode !== container || prior.signature !== signature) {
      const template = container.ownerDocument.createElement("template");
      template.innerHTML = render(projected, editingId, extra).trim();
      const fresh = template.content.firstElementChild;
      if (!fresh) continue;
      if (node?.parentNode === container) {
        captureDisclosures(node)(fresh);
        // Keep unchanged content blocks inside a changed assistant message.
        const a = node.querySelector(".chat-blocks"), b = fresh.querySelector(".chat-blocks");
        if (a && b) {
          const existing = [...a.children], incoming = [...b.children];
          for (let j = 0; j < Math.min(existing.length, incoming.length); j++) {
            if (existing[j].isEqualNode(incoming[j])) incoming[j].replaceWith(existing[j]);
          }
        }
        if (cursor === node) cursor = node.nextElementSibling;
        node.replaceWith(fresh);
      }
      node = fresh;
    }
    if (node !== cursor) {
      // If replacement occupied the correct position, don't move it.
      if (node.parentNode !== container || node.nextElementSibling !== cursor) {
        container.insertBefore(node, cursor);
      }
    } else {
      cursor = cursor.nextElementSibling;
    }
    next.set(key, { node, signature });
  }
  const keep = new Set([...next.values()].map(x => x.node));
  for (const child of [...container.children]) if (!keep.has(child)) child.remove();
  caches.set(container, next);
}

// Streaming updates may bypass reconciliation; a structural update must
// compare against the real DOM rather than a stale signature.
export function invalidateChatMessage(container, id) {
  const entry = caches.get(container)?.get(String(id));
  if (entry) entry.signature = null;
}
