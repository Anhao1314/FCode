"use strict";

/* ZCode 交互骨架接线层（结构与交互对齐 ZCode，视觉走 Kimi）。
 *
 * 这里只做真实能力的交互编排，不伪造任何状态：
 * - 项目胶囊菜单（ProjectComposerMenu）：搜索 + 服务端项目列表 + 绑定/取消绑定 +
 *   手动路径/验证命令 + 侧栏新建项目，全部调用 FCode 已有的真实动作函数。
 * - 侧栏任务列表工具条：列表内即时筛选（接通 app/sidebar.js 原有的 runFilter 与
 *   对话/项目行过滤）+ 视图与分组菜单（分组视图 / 时间线 / 紧凑密度 + 展开/收起全部）。
 * - 权限档位胶囊：只同步图标与色调（点击和权限语义仍由 app.js 全权负责）。
 *
 * 纯逻辑（相对时间、时长、过滤、视图白名单）在 core/zk-layout.js，Node 可测。
 */

import { esc } from "../core/format.js";
import {
  ZK_VIEW_MODES, normalizeZkViewMode, zkFilterProjects, zkSectionsToRestore,
} from "../core/zk-layout.js";

let booted = false;

const SVG_ATTR = 'viewBox="0 0 20 20" fill="none" stroke="currentColor" stroke-width="1.55" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"';

const ICON = {
  folder: `<svg ${SVG_ATTR}><path d="M2.8 5.5a1.5 1.5 0 0 1 1.5-1.5h3.2l1.6 1.8h6.6a1.5 1.5 0 0 1 1.5 1.5v6.9a1.5 1.5 0 0 1-1.5 1.5H4.3a1.5 1.5 0 0 1-1.5-1.5z"/></svg>`,
  folderOpen: `<svg ${SVG_ATTR}><path d="M2.8 5.8a1.4 1.4 0 0 1 1.4-1.4h3.1l1.5 1.7h7.7v7.7a1.4 1.4 0 0 1-1.4 1.4H4.2a1.4 1.4 0 0 1-1.4-1.4z"/><path d="M2.8 9h15.6l-1.2 4.8"/></svg>`,
  check: `<svg ${SVG_ATTR}><path d="m4.5 10.2 3.4 3.4 7.6-7.6"/></svg>`,
  search: `<svg ${SVG_ATTR}><circle cx="8.8" cy="8.8" r="5.6"/><path d="m13 13 4 4"/></svg>`,
  close: `<svg ${SVG_ATTR}><path d="M5.5 5.5l9 9M14.5 5.5l-9 9"/></svg>`,
  plus: `<svg ${SVG_ATTR}><path d="M10 4.5v11M4.5 10h11"/></svg>`,
  off: `<svg ${SVG_ATTR}><circle cx="10" cy="10" r="6.5"/><path d="M5.4 5.4l9.2 9.2"/></svg>`,
  tune: `<svg ${SVG_ATTR}><path d="M3.5 6h13M3.5 14h13"/><circle cx="7.5" cy="6" r="1.8" fill="currentColor" stroke="none"/><circle cx="12.5" cy="14" r="1.8" fill="currentColor" stroke="none"/></svg>`,
  shield: `<svg ${SVG_ATTR}><path d="M10 2.8 4 5.2v4.3c0 3.8 2.6 6.3 6 7.7 3.4-1.4 6-3.9 6-7.7V5.2z"/><path d="m7.3 9.8 1.9 1.9 3.5-3.6"/></svg>`,
  key: `<svg ${SVG_ATTR}><circle cx="7.2" cy="11.8" r="3.6"/><path d="m9.8 9.2 6-6M13 6l2.2 2.2M11.2 7.8l2 2"/></svg>`,
  bolt: `<svg ${SVG_ATTR}><path d="M11.2 2.8 4.6 11h4.6l-.6 6.2L15.4 9h-4.6z"/></svg>`,
};

const APV_ICON_BY_MODE = { consequential: ICON.shield, all: ICON.key, off: ICON.bolt };

function readApprovalMode() {
  try {
    const m = localStorage.getItem("fa.approval");
    if (m === "consequential" || m === "all" || m === "off") return m;
  } catch { /* storage unavailable */ }
  return "consequential";
}

export function mountZkShell(deps = {}) {
  if (booted) return;
  booted = true;
  const d = deps;

  /* ====================================================== 1. 权限胶囊图标同步 */
  function syncApprovalIcon() {
    const btn = document.getElementById("approval-btn");
    const slot = btn && btn.querySelector(".zk-apv-icon");
    if (!slot) return;
    const mode = readApprovalMode();
    if (btn.dataset.apvMode !== mode) btn.dataset.apvMode = mode;
    const markup = APV_ICON_BY_MODE[mode] || ICON.shield;
    if (slot.dataset.iconMarkup !== markup) {
      slot.innerHTML = markup;
      slot.dataset.iconMarkup = markup;
    }
  }
  syncApprovalIcon();
  const apvLabel = document.getElementById("approval-label");
  if (apvLabel && typeof MutationObserver === "function") {
    new MutationObserver(syncApprovalIcon).observe(apvLabel, { childList: true, characterData: true, subtree: true });
  }

  /* ====================================================== 2. 底部直达设置按钮 */
  const footSettingsQuick = document.getElementById("zk-foot-settings");
  if (footSettingsQuick) {
    footSettingsQuick.addEventListener("click", event => {
      event.stopPropagation();
      const target = document.getElementById("foot-settings");
      if (target) target.click();
    });
  }

  /* ====================================================== 3. 项目选择下拉（ProjectComposerMenu） */
  let projectMenu = document.getElementById("zk-project-menu");
  // 与 app.js 的 model menu 同理：放到 body 下用 fixed 定位，避免舞台 transform/overflow 裁剪。
  if (projectMenu && projectMenu.parentElement !== document.body) {
    document.body.appendChild(projectMenu);
  }
  let projMenuOpen = false;
  let projQuery = "";
  let projActiveIndex = 0;
  let projMatches = [];
  const projByKey = new Map();

  function projKeyOf(p, index) {
    return String((p && (p.id || p.path)) || "") + ":" + index;
  }

  function isProjectSelected(p, bound) {
    if (!bound || !p) return false;
    if (bound.projectId && p.id) return String(bound.projectId) === String(p.id);
    return String(bound.path || "") === String(p.path || "");
  }

  function setProjectToggleExpanded(open) {
    for (const el of document.querySelectorAll("[data-zk-project-toggle]")) {
      el.setAttribute("aria-expanded", String(open));
      el.classList.toggle("is-menu-open", open);
    }
  }

  function closeOtherComposerMenus() {
    for (const id of ["approval-menu", "chat-model-menu", "work-model-menu", "composer-add-menu"]) {
      const menu = document.getElementById(id);
      if (menu) menu.hidden = true;
    }
    const apvBtn = document.getElementById("approval-btn");
    if (apvBtn) apvBtn.setAttribute("aria-expanded", "false");
    const modelBtn = document.getElementById("model-btn");
    if (modelBtn) modelBtn.setAttribute("aria-expanded", "false");
    const plusBtn = document.getElementById("composer-open");
    if (plusBtn) {
      plusBtn.setAttribute("aria-expanded", "false");
      plusBtn.classList.remove("open");
    }
  }

  function renderProjectList() {
    const slot = projectMenu && projectMenu.querySelector("[data-zk-proj-list-slot]");
    if (!slot) return;
    const all = (d.getProjects ? d.getProjects() : []) || [];
    const bound = d.getBoundProject ? d.getBoundProject() : null;
    const hasBound = !!(bound && String(bound.path || "").trim());
    projMatches = zkFilterProjects(all, projQuery);
    projByKey.clear();
    projMatches.forEach((p, i) => projByKey.set(projKeyOf(p, i), p));
    if (projActiveIndex >= projMatches.length) projActiveIndex = Math.max(0, projMatches.length - 1);
    if (projActiveIndex < 0) projActiveIndex = 0;

    const maxH = Math.max(120, Math.min(268, window.innerHeight - 260));
    slot.style.maxHeight = maxH + "px";

    if (!projMatches.length) {
      slot.innerHTML = `<div class="zk-proj-empty">${all.length ? "没有匹配的项目" : "还没有项目，点击下方「新建项目」添加"}</div>`;
      return;
    }
    slot.innerHTML = projMatches.map((p, i) => {
      const key = projKeyOf(p, i);
      const selected = isProjectSelected(p, hasBound ? bound : null);
      const name = String(p.name || "").trim() || (String(p.path || "").split("/").filter(Boolean).pop() || "未命名项目");
      const path = String(p.path || "");
      const activeCls = i === projActiveIndex ? " is-active" : "";
      return `<button type="button" class="zk-proj-option${selected ? " is-selected" : ""}${activeCls}" role="menuitemradio" aria-checked="${selected}" data-zk-proj-key="${esc(key)}">
        <span class="zk-proj-ic">${selected ? ICON.folderOpen : ICON.folder}</span>
        <span class="zk-proj-copy"><b class="zk-proj-name">${esc(name)}</b><small class="zk-proj-path" title="${esc(path)}">${esc(path)}</small></span>
        <span class="zk-proj-end"><span class="zk-proj-device">本机</span>${selected ? `<span class="zk-proj-check">${ICON.check}</span>` : ""}</span>
      </button>`;
    }).join("");
  }

  function renderProjectMenuShell() {
    if (!projectMenu) return;
    const bound = d.getBoundProject ? d.getBoundProject() : null;
    const hasBound = !!(bound && String(bound.path || "").trim());
    projectMenu.innerHTML = `<div class="zk-proj-search-wrap">
        <span class="zk-proj-search-ic">${ICON.search}</span>
        <input type="text" class="zk-proj-search" data-zk-proj-search placeholder="搜索项目或设备" aria-label="搜索项目或设备" value="${esc(projQuery)}" autocomplete="off" spellcheck="false">
      </div>
      <div class="zk-proj-list" data-zk-proj-list-slot role="group" aria-label="可选项目"></div>
      <div class="zk-proj-foot">
        <button type="button" class="zk-proj-foot-item${!hasBound ? " is-current" : ""}" data-zk-proj-act="detach">
          <span class="zk-proj-foot-ic">${ICON.off}</span><span>不在项目中工作</span>
          ${!hasBound ? `<span class="zk-proj-foot-check">${ICON.check}</span>` : ""}
        </button>
        <button type="button" class="zk-proj-foot-item" data-zk-proj-act="manual">
          <span class="zk-proj-foot-ic">${ICON.tune}</span><span>设置路径与验证命令…</span>
        </button>
        <button type="button" class="zk-proj-foot-item" data-zk-proj-act="create">
          <span class="zk-proj-foot-ic">${ICON.plus}</span><span>新建项目</span>
        </button>
      </div>`;
    renderProjectList();
  }

  function positionProjectMenu() {
    if (!projectMenu) return;
    const toggle = document.querySelector('#project-composer [data-zk-project-toggle]')
      || document.querySelector("[data-zk-project-toggle]");
    if (!toggle) return;
    const rect = toggle.getBoundingClientRect();
    const width = Math.min(336, window.innerWidth - 24);
    projectMenu.style.width = width + "px";
    projectMenu.style.visibility = "hidden";
    projectMenu.style.left = "0px";
    projectMenu.style.top = "0px";
    const mh = projectMenu.offsetHeight || 340;
    const spaceBelow = window.innerHeight - rect.bottom;
    const openUp = spaceBelow < mh + 20 && rect.top > spaceBelow;
    let top = openUp ? rect.top - mh - 8 : rect.bottom + 8;
    top = Math.max(10, Math.min(window.innerHeight - mh - 10, top));
    const left = Math.max(12, Math.min(window.innerWidth - width - 12, rect.left));
    projectMenu.style.left = Math.round(left) + "px";
    projectMenu.style.top = Math.round(top) + "px";
    projectMenu.style.visibility = "";
  }

  function openProjectMenu() {
    if (!projectMenu) return;
    closeOtherComposerMenus();
    projQuery = "";
    projActiveIndex = 0;
    projMenuOpen = true;
    renderProjectMenuShell();
    projectMenu.hidden = false;
    setProjectToggleExpanded(true);
    positionProjectMenu();
    const input = projectMenu.querySelector("[data-zk-proj-search]");
    if (input) input.focus({ preventScroll: true });
  }

  function closeProjectMenu(restoreFocus = false) {
    if (!projMenuOpen) return;
    projMenuOpen = false;
    if (projectMenu) projectMenu.hidden = true;
    setProjectToggleExpanded(false);
    if (restoreFocus) {
      const toggle = document.querySelector('#project-composer [data-zk-project-toggle]');
      if (toggle) toggle.focus({ preventScroll: true });
    }
  }

  function expandSections(keys) {
    const hidden = new Set(typeof d.hiddenSections === "function" ? d.hiddenSections() : []);
    for (const key of keys) {
      if (!hidden.has(key)) continue;
      const btn = document.querySelector(`[data-section-toggle="${key}"]`);
      if (btn) btn.click();
      hidden.delete(key);
    }
  }

  function syncSectionAria() {
    if (typeof d.hiddenSections !== "function") return;
    const hidden = new Set(d.hiddenSections());
    for (const btn of document.querySelectorAll("[data-section-toggle]")) {
      btn.setAttribute("aria-expanded", String(!hidden.has(btn.dataset.sectionToggle)));
    }
  }

  const projectComposerHost = document.getElementById("project-composer");
  if (projectComposerHost) {
    projectComposerHost.addEventListener("click", event => {
      const clear = event.target.closest("[data-project-context-clear]");
      if (clear) {
        event.preventDefault();
        event.stopPropagation();
        closeProjectMenu();
        d.clearProjectContext?.();
        document.getElementById("composer-ta")?.focus({ preventScroll: true });
        return;
      }
      const toggle = event.target.closest("[data-zk-project-toggle]");
      if (toggle) {
        event.preventDefault();
        event.stopPropagation();
        if (projMenuOpen) closeProjectMenu(true);
        else openProjectMenu();
      }
    });
  }

  if (projectMenu) {
    projectMenu.addEventListener("input", event => {
      const input = event.target.closest("[data-zk-proj-search]");
      if (!input) return;
      projQuery = input.value;
      projActiveIndex = 0;
      renderProjectList();
    });
    projectMenu.addEventListener("click", event => {
      const option = event.target.closest("[data-zk-proj-key]");
      if (option) {
        const project = projByKey.get(option.dataset.zkProjKey);
        if (project) {
          closeProjectMenu();
          d.bindProjectContext?.(project);
          document.getElementById("composer-ta")?.focus({ preventScroll: true });
        }
        return;
      }
      const act = event.target.closest("[data-zk-proj-act]");
      if (!act) return;
      const action = act.dataset.zkProjAct;
      closeProjectMenu();
      if (action === "detach") {
        d.clearProjectContext?.();
        document.getElementById("composer-ta")?.focus({ preventScroll: true });
      } else if (action === "manual") {
        const editBtn = document.querySelector('#project-composer [data-project-context-edit]');
        if (editBtn) editBtn.click();
        const pathInput = document.querySelector('#project-composer [data-project-path]');
        if (pathInput) pathInput.focus({ preventScroll: true });
      } else if (action === "create") {
        expandSections(["projects"]);
        const addBtn = document.querySelector("[data-proj-add]");
        if (addBtn) addBtn.click();
        const form = document.querySelector("[data-proj-form]");
        if (form && form.scrollIntoView) form.scrollIntoView({ block: "nearest" });
        const nameInput = form && form.querySelector('input[name="name"]');
        if (nameInput) nameInput.focus({ preventScroll: true });
      }
    });
    projectMenu.addEventListener("keydown", event => {
      if (event.key === "ArrowDown" || event.key === "ArrowUp") {
        event.preventDefault();
        event.stopPropagation();
        if (!projMatches.length) return;
        projActiveIndex = (projActiveIndex + (event.key === "ArrowDown" ? 1 : -1) + projMatches.length) % projMatches.length;
        for (const el of projectMenu.querySelectorAll(".zk-proj-option")) {
          const opts = Array.from(projectMenu.querySelectorAll(".zk-proj-option"));
          el.classList.toggle("is-active", opts.indexOf(el) === projActiveIndex);
        }
        const activeEl = projectMenu.querySelectorAll(".zk-proj-option")[projActiveIndex];
        if (activeEl && activeEl.scrollIntoView) activeEl.scrollIntoView({ block: "nearest" });
      } else if (event.key === "Enter") {
        event.preventDefault();
        event.stopPropagation();
        const project = projMatches[projActiveIndex] || projMatches[0];
        if (project) {
          closeProjectMenu();
          d.bindProjectContext?.(project);
          document.getElementById("composer-ta")?.focus({ preventScroll: true });
        }
      }
    });
  }

  /* ====================================================== 4. 侧栏即时筛选 */
  const filterBar = document.querySelector("[data-zk-filter-bar]");
  const filterToggle = document.querySelector("[data-zk-filter-toggle]");
  const filterInput = document.getElementById("zk-side-filter-input");
  const filterMeta = document.querySelector("[data-zk-filter-meta]");
  let filterOpen = false;
  let hiddenBeforeFilter = [];

  function setDomRowHidden(el, hide) {
    if (el && el.hidden !== !!hide) el.hidden = !!hide;
  }

  function applyDomFilter(query) {
    const q = String(query || "").trim().toLowerCase();
    document.body.classList.toggle("zk-filtering", !!q);
    const chatRows = Array.from(document.querySelectorAll("#chat-nav .chat-row, [data-pin-nav] .chat-row"));
    let visibleChats = 0;
    for (const row of chatRows) {
      const label = (row.querySelector(".slabel")?.textContent || "").toLowerCase();
      const match = !q || label.includes(q);
      setDomRowHidden(row, !match);
      if (match) visibleChats += 1;
    }
    let visibleProjects = 0;
    for (const block of document.querySelectorAll("[data-proj-block]")) {
      const text = ((block.querySelector(".proj-row")?.textContent || "") + " " + (block.querySelector(".proj-row")?.title || "")).toLowerCase();
      const match = !q || text.includes(q);
      setDomRowHidden(block, !match);
      if (match) visibleProjects += 1;
    }
    const visibleRuns = Array.from(document.querySelectorAll("#pane-chat [data-run]"))
      .filter(el => !el.hidden && el.offsetParent !== null).length;
    if (filterMeta) {
      const showMeta = !!q;
      filterMeta.hidden = !showMeta;
      if (showMeta) {
        const total = visibleChats + visibleProjects + visibleRuns;
        filterMeta.textContent = total
          ? `筛选结果 · ${visibleProjects} 项目 / ${visibleChats} 对话 / ${visibleRuns} 运行`
          : "没有匹配的任务或对话";
      }
    }
    syncSectionAria();
  }

  function applyFilterNow() {
    if (!filterInput) return;
    const raw = filterInput.value || "";
    const q = raw.trim().toLowerCase();
    if (q && typeof d.hiddenSections === "function") {
      for (const key of ["chats", "tasks", "projects"]) {
        if (d.hiddenSections().includes(key)) {
          const btn = document.querySelector(`[data-section-toggle="${key}"]`);
          if (btn) btn.click();
        }
      }
    } else if (!q && hiddenBeforeFilter.length && typeof d.hiddenSections === "function") {
      for (const key of zkSectionsToRestore(hiddenBeforeFilter, d.hiddenSections(), ["pinned", "projects", "chats", "tasks"])) {
        const btn = document.querySelector(`[data-section-toggle="${key}"]`);
        if (btn) btn.click();
      }
    }
    if (d.setRunFilter) d.setRunFilter(q);
    applyDomFilter(q);
    syncSectionAria();
  }

  function setFilterOpen(open) {
    if (!filterBar || !filterToggle || !filterInput) return;
    filterOpen = !!open;
    filterBar.hidden = !filterOpen;
    filterToggle.setAttribute("aria-expanded", String(filterOpen));
    filterToggle.classList.toggle("is-active", filterOpen || !!(filterInput.value || "").trim());
    if (filterOpen) {
      hiddenBeforeFilter = typeof d.hiddenSections === "function" ? d.hiddenSections() : [];
      filterInput.focus({ preventScroll: true });
    } else {
      filterInput.value = "";
      if (d.setRunFilter) d.setRunFilter("");
      applyDomFilter("");
      for (const key of zkSectionsToRestore(hiddenBeforeFilter, typeof d.hiddenSections === "function" ? d.hiddenSections() : [], ["pinned", "projects", "chats", "tasks"])) {
        const btn = document.querySelector(`[data-section-toggle="${key}"]`);
        if (btn) btn.click();
      }
      syncSectionAria();
    }
  }

  if (filterToggle) {
    filterToggle.addEventListener("click", event => {
      event.stopPropagation();
      setFilterOpen(!filterOpen);
    });
  }
  if (filterInput) {
    filterInput.addEventListener("input", () => {
      applyFilterNow();
      if (filterToggle) filterToggle.classList.toggle("is-active", filterOpen || !!(filterInput.value || "").trim());
    });
    filterInput.addEventListener("keydown", event => {
      if (event.key === "Enter" && filterInput.value.trim()) {
        event.preventDefault();
        event.stopPropagation();
        const first = document.querySelector("#chat-nav .chat-row:not([hidden]), .run-rows .run-row:not([hidden]), [data-pin-nav] .chat-row:not([hidden])");
        if (first) first.click();
      }
    });
  }
  const filterClearBtn = document.querySelector("[data-zk-filter-clear]");
  if (filterClearBtn) {
    filterClearBtn.addEventListener("click", event => {
      event.stopPropagation();
      setFilterOpen(false);
      filterToggle?.focus({ preventScroll: true });
    });
  }

  /* ====================================================== 5. 侧栏视图菜单 */
  const viewToggle = document.querySelector("[data-zk-view-toggle]");
  const viewMenu = document.querySelector("[data-zk-view-menu]");
  const VIEW_KEY = "fa.zkSideView";
  let viewMenuOpen = false;
  let viewMode = "grouped";
  try { viewMode = normalizeZkViewMode(localStorage.getItem(VIEW_KEY) || "grouped"); } catch { viewMode = "grouped"; }

  function paintViewMenuState() {
    document.body.dataset.zkSideView = viewMode;
    if (viewToggle) viewToggle.classList.toggle("is-active", viewMode !== "grouped");
    if (viewMenu) {
      for (const item of viewMenu.querySelectorAll("[data-zk-view-mode]")) {
        const selected = item.dataset.zkViewMode === viewMode;
        item.setAttribute("aria-checked", String(selected));
        item.classList.toggle("is-selected", selected);
      }
    }
  }

  function applyViewMode(mode, persist = true) {
    viewMode = normalizeZkViewMode(mode);
    paintViewMenuState();
    if (viewMode === "timeline") expandSections(["chats", "tasks"]);
    syncSectionAria();
    if (persist) {
      try { localStorage.setItem(VIEW_KEY, viewMode); } catch { /* quota */ }
    }
  }

  function setViewMenuOpen(open) {
    if (!viewMenu || !viewToggle) return;
    viewMenuOpen = !!open;
    viewMenu.hidden = !viewMenuOpen;
    viewToggle.setAttribute("aria-expanded", String(viewMenuOpen));
    viewToggle.classList.toggle("is-menu-open", viewMenuOpen);
    if (viewMenuOpen) paintViewMenuState();
  }

  if (viewToggle) {
    viewToggle.addEventListener("click", event => {
      event.stopPropagation();
      setViewMenuOpen(!viewMenuOpen);
    });
  }
  if (viewMenu) {
    viewMenu.addEventListener("click", event => {
      const modeBtn = event.target.closest("[data-zk-view-mode]");
      if (modeBtn) {
        applyViewMode(modeBtn.dataset.zkViewMode);
        setViewMenuOpen(false);
        viewToggle?.focus({ preventScroll: true });
        return;
      }
      const actBtn = event.target.closest("[data-zk-view-act]");
      if (!actBtn) return;
      const expand = actBtn.dataset.zkViewAct === "expand";
      const keys = ["pinned", "projects", "chats", "tasks"];
      const hiddenSet = new Set(typeof d.hiddenSections === "function" ? d.hiddenSections() : []);
      for (const key of keys) {
        const isHidden = hiddenSet.has(key);
        if ((expand && isHidden) || (!expand && !isHidden)) {
          const btn = document.querySelector(`[data-section-toggle="${key}"]`);
          if (btn) btn.click();
        }
      }
      syncSectionAria();
      setViewMenuOpen(false);
    });
  }
  applyViewMode(viewMode, false);

  /* ====================================================== 6. 外部点击 / Esc / 缩放 */
  document.addEventListener("pointerdown", event => {
    const target = event.target;
    if (!(target instanceof Element)) return;
    if (projMenuOpen && !target.closest("#zk-project-menu") && !target.closest("[data-zk-project-toggle]")) {
      closeProjectMenu();
    }
    if (viewMenuOpen && !target.closest(".zk-list-toolbar")) {
      setViewMenuOpen(false);
    }
  });

  window.addEventListener("keydown", event => {
    if (event.key !== "Escape") return;
    if (projMenuOpen) {
      event.preventDefault();
      event.stopPropagation();
      closeProjectMenu(true);
      return;
    }
    if (viewMenuOpen) {
      event.preventDefault();
      event.stopPropagation();
      setViewMenuOpen(false);
      viewToggle?.focus({ preventScroll: true });
      return;
    }
    if (filterOpen && document.activeElement === filterInput && filterInput) {
      event.preventDefault();
      event.stopPropagation();
      if (filterInput.value) {
        filterInput.value = "";
        applyFilterNow();
      } else {
        setFilterOpen(false);
        filterToggle?.focus({ preventScroll: true });
      }
    }
  }, true);

  window.addEventListener("resize", () => {
    if (projMenuOpen) closeProjectMenu();
    if (viewMenuOpen) setViewMenuOpen(false);
  });
  const scroller = document.querySelector(".center > .main");
  if (scroller) scroller.addEventListener("scroll", () => { if (projMenuOpen) closeProjectMenu(); }, { passive: true });
}
