/* Preview targets: which workspace files the right-hand preview pane renders
 * live, and the sandboxed URLs it uses. Pure functions only — no DOM.
 *
 * HTML/SVG go through the sandboxed `preview/<path>` route (opaque origin,
 * scripts allowed). The workspace path stays in the URL path — encoded per
 * segment — so a multi-file page resolves its relative stylesheets, scripts
 * and images inside the same jailed route. Media reuses the byte routes. */
import { esc } from "./format.js";

const validRunId = id => typeof id === "string" && /^[a-zA-Z0-9_-]{1,128}$/.test(id);
const HTML_TYPES = new Set(["html", "htm", "svg"]);
const IMAGE_TYPES = new Set(["png", "jpg", "jpeg", "gif", "webp"]);
const VIDEO_TYPES = new Set(["mp4", "webm", "mov", "m4v", "mkv", "avi"]);
const AUDIO_TYPES = new Set(["mp3", "wav", "m4a", "ogg"]);

export function previewKind(path) {
  const text = String(path || "");
  const dot = text.lastIndexOf(".");
  if (dot <= 0) return "";
  const ext = text.slice(dot + 1).toLowerCase();
  if (HTML_TYPES.has(ext)) return "html";
  if (IMAGE_TYPES.has(ext)) return "image";
  if (VIDEO_TYPES.has(ext)) return "video";
  if (AUDIO_TYPES.has(ext)) return "audio";
  return "";
}

export function validPreviewPath(path) {
  return typeof path === "string" && path.length > 0 && path.length <= 512 &&
    !path.startsWith("/") && !path.startsWith("~") && !/[\\:\u0000-\u001f\u007f]/.test(path) &&
    path.split("/").every(x => x && x !== "." && x !== ".." && x !== ".git") && !!previewKind(path);
}

const enc = encodeURIComponent;

export function previewFrameUrl(runId, path) {
  if (!validRunId(runId) || !validPreviewPath(path)) return "";
  const relative = path.split("/").map(enc).join("/");
  return `/api/runs/${enc(runId)}/preview/${relative}`;
}

export function previewMediaUrl(runId, path) {
  if (!validRunId(runId) || !validPreviewPath(path)) return "";
  const route = previewKind(path) === "video" ? "workspace-preview" : "workspace-media";
  return `/api/runs/${enc(runId)}/${route}?path=${enc(path)}`;
}

export function previewUrl(runId, path) {
  const kind = previewKind(path);
  if (!kind) return "";
  return kind === "html" ? previewFrameUrl(runId, path) : previewMediaUrl(runId, path);
}

export function previewButton(path, runId) {
  if (!validRunId(runId) || !validPreviewPath(path)) return "";
  return `<button type="button" class="artifact-open-btn preview-open-btn" data-preview-path="${esc(path)}" data-preview-run="${esc(runId)}">预览</button>`;
}
