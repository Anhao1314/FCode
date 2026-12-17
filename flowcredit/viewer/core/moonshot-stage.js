/* A quiet, task-first opening scene. The composer is the primary object;
   navigation, project context and model controls stay in their established shell. */
import { esc } from "./format.js";
import { aiAvatarHtml } from "./ai-avatar.js";

const SUGGESTIONS = {
  work: [
    ["审计一个目录", "审计这个目录，先列出证据清单，再按严重程度排序。"],
    ["修一个 bug", "定位并修复这个 bug：先复现，再给出最小补丁和验证结果。"],
    ["整理项目结构", "整理这个项目的结构，指出职责不清和重复代码，并给出改动建议。"],
    ["写一个脚本", "写一个脚本完成这个任务，并附上运行方式和验证结果。"],
  ],
  chat: [
    ["解释这段代码", "解释这段代码在做什么，以及它最容易出错的地方。"],
    ["总结一份文档", "总结这份文档的关键结论、证据和仍未解决的问题。"],
    ["起草一个方案", "起草一个可执行方案，写清步骤、风险和验收方式。"],
    ["查一个事实", "查清这个事实，给出出处，并区分事实与推断。"],
  ],
};

export function moonshotStageHtml(note, options = {}) {
  const chat = !!options.chat;
  const mode = chat ? "CHAT" : "WORK";
  const title = chat ? "想从哪里开始？" : "今天想完成什么？";
  const suggestions = (chat ? SUGGESTIONS.chat : SUGGESTIONS.work)
    .map(([label, prompt]) => `<button type="button" class="stage-suggestion" data-stage-prompt="${esc(prompt)}">${esc(label)}</button>`)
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
