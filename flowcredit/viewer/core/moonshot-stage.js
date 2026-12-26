/* A quiet, task-first opening scene. The composer is the primary object;
   navigation, project context and model controls stay in their established shell. */
import { esc } from "./format.js";
import { aiAvatarHtml } from "./ai-avatar.js";

const SUGGESTION_ICONS = {
  scan: '<circle cx="11" cy="11" r="6.5"/><path d="M16 16l4 4M8 11h6M11 8v6"/>',
  fix: '<path d="M14.5 6.5a4 4 0 0 0-5 5L4 17l3 3 5.5-5.5a4 4 0 0 0 5-5l-2.5 2.5-3-3 2.5-2.5z"/>',
  tree: '<rect x="3.5" y="3.5" width="5" height="4" rx="1"/><rect x="3.5" y="16.5" width="5" height="4" rx="1"/><rect x="15.5" y="10" width="5" height="4" rx="1"/><path d="M6 7.5v9M8.5 12h7"/>',
  code: '<path d="M8.5 7L4 12l4.5 5M15.5 7L20 12l-4.5 5M13.5 4.5l-3 15"/>',
  explain: '<circle cx="12" cy="12" r="8.5"/><path d="M9.8 9.5a2.3 2.3 0 1 1 3.3 2.1c-.8.4-1.1.9-1.1 1.9M12 16.6h.01"/>',
  doc: '<path d="M6 3.5h8l4 4V20.5H6z"/><path d="M14 3.5v4h4M9 12h6M9 15.5h6"/>',
  plan: '<rect x="4" y="4" width="16" height="16" rx="3"/><path d="M8 9h8M8 12.5h8M8 16h4.5"/>',
  search: '<circle cx="12" cy="12" r="8.5"/><path d="M12 3.5c2.5 2.2 3.8 5 3.8 8.5s-1.3 6.3-3.8 8.5c-2.5-2.2-3.8-5-3.8-8.5s1.3-6.3 3.8-8.5zM3.5 12h17"/>',
};

const SUGGESTIONS = {
  work: [
    ["审计一个目录", "审计这个目录，先列出证据清单，再按严重程度排序。", "scan"],
    ["修一个 bug", "定位并修复这个 bug：先复现，再给出最小补丁和验证结果。", "fix"],
    ["整理项目结构", "整理这个项目的结构，指出职责不清和重复代码，并给出改动建议。", "tree"],
    ["写一个脚本", "写一个脚本完成这个任务，并附上运行方式和验证结果。", "code"],
  ],
  chat: [
    ["解释这段代码", "解释这段代码在做什么，以及它最容易出错的地方。", "explain"],
    ["总结一份文档", "总结这份文档的关键结论、证据和仍未解决的问题。", "doc"],
    ["起草一个方案", "起草一个可执行方案，写清步骤、风险和验收方式。", "plan"],
    ["查一个事实", "查清这个事实，给出出处，并区分事实与推断。", "search"],
  ],
};

export function moonshotStageHtml(note, options = {}) {
  const chat = !!options.chat;
  const mode = chat ? "CHAT" : "WORK";
  const title = chat ? "想从哪里开始？" : "今天想完成什么？";
  const suggestions = (chat ? SUGGESTIONS.chat : SUGGESTIONS.work)
    .map(([label, prompt, iconKey]) => `<button type="button" class="stage-suggestion" data-stage-prompt="${esc(prompt)}"><span class="stage-s-icon" aria-hidden="true"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round">${SUGGESTION_ICONS[iconKey] || SUGGESTION_ICONS.plan}</svg></span><span class="stage-s-label">${esc(label)}</span></button>`)
    .join("");
  return `<section class="stage-empty moonshot-stage${chat ? " is-chat" : ""}" aria-label="${chat ? "开始对话" : "开始任务"}">
    <div class="moonshot-stage-copy">
      <div class="stage-mascot" aria-hidden="true">${aiAvatarHtml("idle", 84)}</div>
      <div class="moonshot-kicker"><span class="moonshot-pixel" aria-hidden="true"></span><span>FCODE</span><span class="stage-badge">${mode}</span></div>
      <h1 class="stage-mark moonshot-title">${title}</h1>
    </div>
    <div class="stage-dock" id="stage-dock"></div>
    <div class="stage-suggestions" aria-label="快捷开始">${suggestions}</div>
    <p class="stage-note">${esc(note)}</p>
  </section>`;
}
