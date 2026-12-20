/* The right preview sidebar: a full-height, in-flow frame of the shell — the
 * mirror of the left sidebar (same collapse and resize logic, its toggle in
 * the topbar next to the rail toggle). It renders a delivered web page live in
 * a sandboxed frame, or an image/video/audio file. The frame never gets the
 * console's origin: scripts run, but nothing in the preview can read console
 * data (the server sends the sandbox CSP; the iframe repeats it).
 * Pure helpers live in core/preview-target.js; this file is the DOM shell.
 *
 * Lifecycle: the stage is repainted only when the rendered key
 * (`runId + path`) changes or the user asks for an explicit refresh, so
 * collapse/expand, the topbar toggle and re-clicking 预览 on the same file keep
 * the live document (input, script state, playback) intact. Switching to a
 * different run or leaving run context releases the document (`retainRun`). */
import { previewKind, previewUrl, validPreviewPath } from "../core/preview-target.js";

const WIDTH_KEY = "fa.previewWidth";
const DEFAULT_WIDTH = 600, MIN_WIDTH = 360, MAX_WIDTH = 960;
//: Mirrors the server's CSP sandbox. No `allow-same-origin`, ever.
export const PREVIEW_SANDBOX = "allow-scripts allow-forms allow-modals allow-popups allow-downloads";
const EMPTY_HTML = '<p class="pp-empty">还没有打开预览：在产物条目上点「预览」，或从顶栏随时展开这个侧栏。</p>';
const validRunId = id => typeof id === "string" && /^[a-zA-Z0-9_-]{1,128}$/.test(id);

//: The identity of a rendered preview document. Pure, so node:test can pin it.
export function previewKey(runId, path) {
  return runId && path ? `${runId}\u0000${path}` : "";
}

//: Whether the stage must be repainted: only a different document or an
//: explicit refresh; collapse/expand and the same file are a no-op.
export function shouldRepaint(renderedKey, nextKey, { force = false } = {}) {
  return !!force || String(renderedKey || "") !== String(nextKey || "");
}

export function previewStageHtml(kind, url, path, esc) {
  if (kind === "html") {
    return `<iframe class="pp-frame" title="${esc(path)}" sandbox="${PREVIEW_SANDBOX}" referrerpolicy="no-referrer" src="${esc(url)}"></iframe>`;
  }
  if (kind === "image") return `<img class="pp-media pp-image" alt="${esc(path)}" src="${esc(url)}">`;
  if (kind === "video") return `<video class="pp-media pp-video" controls playsinline preload="metadata" src="${esc(url)}"></video>`;
  return `<audio class="pp-media pp-audio" controls preload="metadata" src="${esc(url)}"></audio>`;
}

function escText(value) {
  return String(value).replace(/[&<>"']/g, ch => (
    { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[ch]
  ));
}

export function createPreviewPane({ onOpen, onCollapse } = {}) {
  const app = document.getElementById("app");
  const frame = document.getElementById("preview-frame");
  const stage = document.getElementById("pp-stage");
  const title = document.getElementById("preview-title");
  const reload = document.getElementById("pp-reload");
  const external = document.getElementById("pp-external");
  const resizer = document.getElementById("preview-resizer");
  const toggle = document.getElementById("preview-toggle");
  let current = null;
  //: Key of the document currently mounted in #pp-stage ("" = empty state).
  let rendered = "";
  let preferredWidth = DEFAULT_WIDTH;

  function viewportMaxWidth() {
    const ratio = Math.round(window.innerWidth * 0.55 / 8) * 8;
    return Math.max(MIN_WIDTH, Math.min(MAX_WIDTH, ratio));
  }
  function clampWidth(value, ceiling = MAX_WIDTH) {
    const numeric = Number.parseFloat(value);
    return Math.round(Math.max(MIN_WIDTH, Math.min(ceiling,
      Number.isFinite(numeric) ? numeric : DEFAULT_WIDTH)) / 8) * 8;
  }
  function applyWidth(persist = false) {
    const ceiling = viewportMaxWidth();
    const width = clampWidth(preferredWidth, ceiling);
    document.documentElement.style.setProperty("--preview-w", `${width}px`);
    resizer?.setAttribute("aria-valuenow", String(width));
    resizer?.setAttribute("aria-valuemin", String(MIN_WIDTH));
    resizer?.setAttribute("aria-valuemax", String(ceiling));
    if (persist) {
      try { localStorage.setItem(WIDTH_KEY, String(preferredWidth)); } catch { /* storage denied */ }
    }
    return width;
  }
  function setWidth(value, persist = true) {
    preferredWidth = clampWidth(value, MAX_WIDTH);
    return applyWidth(persist);
  }
  try {
    preferredWidth = clampWidth(localStorage.getItem(WIDTH_KEY) || DEFAULT_WIDTH, MAX_WIDTH);
  } catch { preferredWidth = DEFAULT_WIDTH; }
  applyWidth(false);
  window.addEventListener("resize", () => { if (isOpen()) applyWidth(false); });

  function isOpen() { return !!app && app.classList.contains("preview-open"); }
  function setOpen(open) {
    if (!app || !frame) return;
    if (open === isOpen()) return;
    app.classList.toggle("preview-open", open);
    frame.setAttribute("aria-hidden", String(!open));
    frame.inert = !open;
    toggle?.setAttribute("aria-expanded", String(open));
    if (open) { applyWidth(false); onOpen?.(); } else { onCollapse?.(); }
  }
  function updateHeader() {
    if (!title) return;
    if (!current) {
      title.textContent = "预览";
      if (reload) reload.disabled = true;
      if (external) { external.hidden = true; external.removeAttribute("href"); }
      return;
    }
    title.textContent = current.path;
    if (reload) reload.disabled = false;
    if (external) { external.hidden = false; external.setAttribute("href", current.url); }
  }
  function paint({ force = false } = {}) {
    if (!stage) return;
    const key = previewKey(current?.runId, current?.path);
    const mounted = !!stage.querySelector(".pp-frame, .pp-media");
    if (!shouldRepaint(rendered, key, { force }) && (key === "" || mounted)) {
      // Same document already mounted: keep the live frame and its state,
      // only make sure the header reflects it.
      updateHeader();
      return;
    }
    stage.dataset.previewKind = current ? current.kind : "";
    if (!current) {
      stage.innerHTML = EMPTY_HTML;
      rendered = "";
      updateHeader();
      return;
    }
    stage.innerHTML = previewStageHtml(current.kind, current.url, current.path, escText);
    rendered = key;
    updateHeader();
  }
  function open(runId, path) {
    if (!validRunId(runId) || !validPreviewPath(path)) return;
    const kind = previewKind(path);
    const url = previewUrl(runId, path);
    if (!kind || !url) return;
    const same = !!current && current.runId === runId && current.path === path;
    if (!same) current = { runId, path, kind, url };
    paint();  // idempotent: re-clicking 预览 on the open file keeps its state
    setOpen(true);
  }
  // Collapse keeps the loaded preview (and its live document) so the toggle or
  // a 预览 button can bring it back without reloading.
  function close() { setOpen(false); }
  function toggleOpen() {
    if (isOpen()) { close(); return; }
    paint();  // no-op when a preview is mounted; placeholder only when empty
    setOpen(true);
  }
  // Explicit refresh: the one action that rebuilds the document.
  function refresh() { if (current) paint({ force: true }); }
  // Release the mounted document without changing the open/closed state.
  function clear() {
    if (!current && !rendered && !stage?.querySelector(".pp-frame, .pp-media")) return false;
    current = null;
    paint();  // key "" differs from rendered → placeholder, old frame destroyed
    return true;
  }
  // Keep the preview only while the shown context is this run: returning true
  // means the old document was released (and the pane collapsed — the panel
  // belongs to the run it was opened for).
  function retainRun(runId) {
    if (!current) return false;
    if (runId && current.runId === runId) return false;
    clear();
    close();
    return true;
  }
  toggle?.addEventListener("click", toggleOpen);
  reload?.addEventListener("click", refresh);
  frame?.querySelector('[data-pp="close"]')?.addEventListener("click", close);
  document.querySelectorAll("[data-preview-close]").forEach(node => node.addEventListener("click", close));
  frame?.addEventListener("keydown", event => { if (event.key === "Escape") close(); });

  resizer?.addEventListener("keydown", event => {
    const now = Number(resizer.getAttribute("aria-valuenow"));
    const ceiling = viewportMaxWidth();
    // Right sidebar: the left edge moving left grows it.
    const next = event.key === "ArrowLeft" ? now + 24 : event.key === "ArrowRight" ? now - 24
      : event.key === "Home" ? MIN_WIDTH : event.key === "End" ? ceiling
        : event.key === "PageUp" ? now + 96 : event.key === "PageDown" ? now - 96 : null;
    if (next === null) return;
    event.preventDefault(); setWidth(next);
  });
  resizer?.addEventListener("dblclick", () => setWidth(DEFAULT_WIDTH));
  resizer?.addEventListener("pointerdown", event => {
    if (event.button !== 0) return;
    event.preventDefault();
    resizer.classList.add("dragging");
    resizer.focus({ preventScroll: true });
    try { resizer.setPointerCapture(event.pointerId); } catch { /* older browser */ }
    const startX = event.clientX, startWidth = Number(resizer.getAttribute("aria-valuenow"));
    const move = moveEvent => setWidth(startWidth + startX - moveEvent.clientX, false);
    const up = () => {
      resizer.classList.remove("dragging");
      resizer.removeEventListener("pointermove", move);
      resizer.removeEventListener("pointerup", up);
      resizer.removeEventListener("pointercancel", up);
      const currentWidth = parseFloat(getComputedStyle(document.documentElement).getPropertyValue("--preview-w"));
      if (Number.isFinite(currentWidth)) setWidth(currentWidth);
    };
    resizer.addEventListener("pointermove", move);
    resizer.addEventListener("pointerup", up);
    resizer.addEventListener("pointercancel", up);
  });
  return { open, close, toggle: toggleOpen, isOpen, refresh, clear, retainRun, renderedKey: () => rendered };
}
