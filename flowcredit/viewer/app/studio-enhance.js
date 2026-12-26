/* Studio 交互渲染增强层（ZCode 布局 × Kimi 风格）
 *
 * 只做幂等、非破坏性的 DOM 渐进增强：
 * 将助手回答中的 Markdown <table> 包入 ZCode 式圆角横向滚动卡片。
 * 不替换 table 节点、不改 id / data-* / 事件委托；
 * 「回到最新」沿用应用原生 #scroll-latest 按钮（样式在 zcode-kimi.css 收口）。
 */

const TABLE_CARD_CLASS = "zk-table-card";

export function wrapMarkdownTables(root) {
  if (!root || typeof root.querySelectorAll !== "function") return 0;
  let count = 0;
  const tables = root.querySelectorAll(".chat-md table, .th-answer table, .th-md table");
  for (const table of tables) {
    const parent = table.parentElement;
    if (!parent || parent.classList.contains(TABLE_CARD_CLASS)) continue;
    if (parent.closest(".chat-code-wrap")) continue;
    const wrap = document.createElement("div");
    wrap.className = TABLE_CARD_CLASS;
    wrap.setAttribute("role", "region");
    wrap.setAttribute("aria-label", "表格（可横向滚动）");
    wrap.tabIndex = 0;
    parent.insertBefore(wrap, table);
    wrap.appendChild(table);
    count += 1;
  }
  return count;
}

export function bootStudioEnhance(doc = document) {
  if (!doc || !doc.querySelector) return null;
  const workspace = doc.getElementById("workspace");
  if (!workspace || typeof MutationObserver === "undefined") return null;

  let raf = 0;
  const schedule = () => {
    if (raf) return;
    raf = window.requestAnimationFrame(() => {
      raf = 0;
      wrapMarkdownTables(workspace);
    });
  };

  const observer = new MutationObserver(schedule);
  observer.observe(workspace, { childList: true, subtree: true });
  schedule();
  return { disconnect: () => observer.disconnect(), sync: () => wrapMarkdownTables(workspace) };
}

if (typeof document !== "undefined" && typeof window !== "undefined") {
  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", () => bootStudioEnhance(document), { once: true });
  } else {
    bootStudioEnhance(document);
  }
}
